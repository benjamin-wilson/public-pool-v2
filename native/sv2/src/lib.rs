//! Only the authenticated record layer and key-file operations live here.
//! Blood owns the sockets, framing limits, protocol and Bitcoin decisions.
//!
//! ABI contract shared with native/sv2.h: callers pass valid nonoverlapping
//! buffers, a shared read-only authority and one exclusively owned transport
//! per socket. Destruction happens once, after all users have finished.
//! Every failure is terminal for the affected Noise state.
use framing_sv2::header::Header;
use noise_sv2::{
    NoiseEngine, Responder, AEAD_MAC_LEN, ELLSWIFT_ENCODING_SIZE,
    INITIATOR_EXPECTED_HANDSHAKE_MESSAGE_SIZE,
};
use secp256k1::{rand::rngs::OsRng, Keypair, Secp256k1, SecretKey};
use std::{
    fs::OpenOptions,
    io::{Read, Write},
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    panic::{catch_unwind, AssertUnwindSafe},
    path::Path,
    ptr, slice, str,
};
use zeroize::Zeroizing;

const MAX_PAYLOAD: usize = 4096;
const HEADER: usize = Header::SIZE;
const TAG: usize = AEAD_MAC_LEN;

struct Authority(Keypair);

impl Drop for Authority {
    fn drop(&mut self) {
        self.0.non_secure_erase();
    }
}

impl Authority {
    fn load(path: &Path, create: bool) -> Option<Self> {
        let ctx = Secp256k1::new();
        let mut key = if create {
            let mut file = OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .open(path)
                .ok()?;
            let sk = SecretKey::new(&mut OsRng);
            let text = Zeroizing::new(sk.display_secret().to_string());
            file.write_all(text.as_bytes()).ok()?;
            file.write_all(b"\n").ok()?;
            file.sync_all().ok()?;
            sk
        } else {
            // Reject non-regular files and broad access. O_NONBLOCK also
            // prevents startup getting stuck opening a misconfigured FIFO.
            let file = OpenOptions::new()
                .read(true)
                .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
                .open(path)
                .ok()?;
            let meta = file.metadata().ok()?;
            if !meta.is_file() || meta.permissions().mode() & 0o037 != 0 {
                return None;
            }
            let mut bytes = Zeroizing::new(Vec::with_capacity(129));
            file.take(129).read_to_end(&mut bytes).ok()?;
            if bytes.len() > 128 {
                return None;
            }
            let value = str::from_utf8(&bytes).ok()?.trim_end_matches(['\r', '\n']);
            if value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit()) {
                // The original public-pool authority format.
                value.parse::<SecretKey>().ok()?
            } else {
                let raw = Zeroizing::new(bs58::decode(value).with_check(None).into_vec().ok()?);
                SecretKey::from_slice(&raw).ok()?
            }
        };
        let pair = Keypair::from_secret_key(&ctx, &key);
        key.non_secure_erase();
        Some(Self(pair))
    }

    fn public_key(&self) -> String {
        let mut versioned = [0u8; 34];
        versioned[..2].copy_from_slice(&1u16.to_le_bytes());
        versioned[2..].copy_from_slice(&self.0.x_only_public_key().0.serialize());
        bs58::encode(versioned).with_check().into_string()
    }
}

struct Transport {
    noise: NoiseEngine,
    // No allocation based on an untrusted length. Reuse the space between records.
    scratch: Vec<u8>,
    expected: Option<usize>,
}

impl Transport {
    fn decrypt(&mut self, input: &[u8]) -> Option<&[u8]> {
        self.scratch.clear();
        self.scratch.extend_from_slice(input);
        self.noise.decrypt(&mut self.scratch).ok()?;
        Some(&self.scratch)
    }

    fn encrypt(&mut self, input: &[u8], dst: &mut [u8]) -> Option<()> {
        self.scratch.clear();
        self.scratch.extend_from_slice(input);
        self.noise.encrypt(&mut self.scratch).ok()?;
        dst.copy_from_slice(&self.scratch);
        Some(())
    }

    fn read_header(&mut self, input: &[u8]) -> Option<u64> {
        if self.expected.is_some() || input.len() != HEADER + TAG {
            return None;
        }
        let h = Header::from_bytes(self.decrypt(input)?).ok()?;
        let len = h.payload_length();
        if !(1..=MAX_PAYLOAD).contains(&len) {
            return None;
        }
        self.expected = Some(len);
        Some((u64::from(h.ext_type()) << 32) | (u64::from(h.msg_type()) << 24) | len as u64)
    }

    fn read_body(&mut self, input: &[u8], dst: &mut [u8]) -> Option<()> {
        let len = self.expected.take()?;
        if input.len() != len + TAG || dst.len() != len {
            return None;
        }
        dst.copy_from_slice(self.decrypt(input)?);
        Some(())
    }

    fn seal(&mut self, input: &[u8], dst: &mut [u8]) -> Option<()> {
        let h = Header::from_bytes(input).ok()?;
        if !(1..=MAX_PAYLOAD).contains(&h.payload_length())
            || input.len() != HEADER + h.payload_length()
            || dst.len() != input.len() + 2 * TAG
        {
            return None;
        }
        self.encrypt(&input[..HEADER], &mut dst[..HEADER + TAG])?;
        self.encrypt(&input[HEADER..], &mut dst[HEADER + TAG..])
    }
}

// Never unwind through the C ABI. The caller tears down a failed session.
fn boundary<T: Default>(run: impl FnOnce() -> Option<T>) -> T {
    catch_unwind(AssertUnwindSafe(run))
        .ok()
        .flatten()
        .unwrap_or_default()
}

#[no_mangle]
unsafe extern "C" fn pool_sv2_authority(
    name: *const u8,
    n: usize,
    create: i32,
    out: *mut u8,
    size: usize,
) -> *mut Authority {
    boundary(|| {
        if name.is_null() || n == 0 || n > 4096 || out.is_null() || size != 64 {
            return None;
        }
        let path = str::from_utf8(slice::from_raw_parts(name, n)).ok()?;
        let authority = Authority::load(Path::new(path), create == 1)?;
        let key = authority.public_key();
        if key.len() >= size {
            return None;
        }
        let buf = slice::from_raw_parts_mut(out, size);
        buf.fill(0);
        buf[..key.len()].copy_from_slice(key.as_bytes());
        Some(Box::into_raw(Box::new(authority)))
    })
}

#[no_mangle]
unsafe extern "C" fn pool_sv2_release(ctx: *mut Authority) {
    if !ctx.is_null() {
        drop(Box::from_raw(ctx))
    }
}

#[no_mangle]
unsafe extern "C" fn pool_sv2_accept(
    ctx: *const Authority,
    src: *const u8,
    n: usize,
    out: *mut u8,
    size: usize,
) -> *mut Transport {
    boundary(|| {
        let authority = ctx.as_ref()?;
        if src.is_null()
            || n != ELLSWIFT_ENCODING_SIZE
            || out.is_null()
            || size != INITIATOR_EXPECTED_HANDSHAKE_MESSAGE_SIZE
        {
            return None;
        }
        let first = slice::from_raw_parts(src, n).try_into().ok()?;
        // Fresh responder and transport state for every authenticated connection.
        let mut responder = Responder::new(authority.0, 86400);
        let (second, noise) = responder.step_1(first).ok()?;
        ptr::copy_nonoverlapping(second.as_ptr(), out, size);
        Some(Box::into_raw(Box::new(Transport {
            noise,
            scratch: Vec::new(),
            expected: None,
        })))
    })
}

#[no_mangle]
unsafe extern "C" fn pool_sv2_free(peer: *mut Transport) {
    if !peer.is_null() {
        drop(Box::from_raw(peer))
    }
}

#[no_mangle]
unsafe extern "C" fn pool_sv2_header(peer: *mut Transport, src: *const u8, n: usize) -> u64 {
    boundary(|| {
        if src.is_null() || n != HEADER + TAG {
            return None;
        }
        peer.as_mut()?.read_header(slice::from_raw_parts(src, n))
    })
}

#[no_mangle]
unsafe extern "C" fn pool_sv2_record(
    peer: *mut Transport,
    seal: i32,
    src: *const u8,
    n: usize,
    out: *mut u8,
    size: usize,
) -> i32 {
    boundary(|| {
        if src.is_null()
            || out.is_null()
            || n > MAX_PAYLOAD + TAG
            || size > MAX_PAYLOAD + HEADER + 2 * TAG
        {
            return None;
        }
        let input = slice::from_raw_parts(src, n);
        let dst = slice::from_raw_parts_mut(out, size);
        let session = peer.as_mut()?;
        if seal == 1 {
            session.seal(input, dst)?;
        } else {
            session.read_body(input, dst)?;
        }
        Some(1)
    })
}
