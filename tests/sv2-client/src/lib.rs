//! Test-only SRI initiator. No dependency on the pool or its bindings.
//! Python owns the loopback sockets. It supplies a 64-byte first buffer,
//! a 234-byte response and exact lengths for subsequent record windows.
use binary_sv2::GetSize;
use codec_sv2::{
    Decrypted, Handshake, InitiatorSent, MessageFrame, NoiseDecoder, NoiseEncoder, SerializedFrame,
    TransportDecryptState, TransportEncryptState,
};
use key_utils::Secp256k1PublicKey;
use noise_sv2::Initiator;
use parsers_sv2::{IsSv2Message, MiningDeviceMessages};
use std::{
    panic::{catch_unwind, AssertUnwindSafe},
    ptr, slice, str,
};

struct Client {
    hello: Option<Handshake<InitiatorSent>>,
    tx: Option<TransportEncryptState>,
    rx: Option<TransportDecryptState>,
    encoder: NoiseEncoder,
    decoder: NoiseDecoder,
}

fn checked<T: Default>(f: impl FnOnce() -> Option<T>) -> T {
    catch_unwind(AssertUnwindSafe(f))
        .ok()
        .flatten()
        .unwrap_or_default()
}

#[no_mangle]
unsafe extern "C" fn client_start(pk: *const u8, len: usize, first: *mut u8) -> *mut Client {
    checked(|| {
        let pubkey = str::from_utf8(slice::from_raw_parts(pk, len))
            .ok()?
            .parse::<Secp256k1PublicKey>()
            .ok()?;
        let initiator = Initiator::from_raw_k(pubkey.into_bytes()).ok()?;
        let (act1, state) = Handshake::initiator(initiator).step_0().ok()?;
        if act1.payload().len() != 64 {
            return None;
        }
        ptr::copy_nonoverlapping(act1.payload().as_ptr(), first, 64);
        Some(Box::into_raw(Box::new(Client {
            hello: Some(state),
            tx: None,
            rx: None,
            encoder: NoiseEncoder::new(),
            decoder: NoiseDecoder::new(),
        })))
    })
}

#[no_mangle]
unsafe extern "C" fn client_finish(peer: *mut Client, second: *const u8, len: usize) -> i32 {
    checked(|| {
        let c = peer.as_mut()?;
        let act2 = slice::from_raw_parts(second, len).try_into().ok()?;
        let (tx, rx) = c.hello.take()?.step_2(act2).ok()?.split();
        c.tx = Some(tx);
        c.rx = Some(rx);
        Some(1)
    })
}

#[no_mangle]
unsafe extern "C" fn client_free(peer: *mut Client) {
    if !peer.is_null() {
        drop(Box::from_raw(peer))
    }
}

// Round-trip each valid message through SRI's typed Mining Protocol parsers.
// The bypass only creates negative test cases on a disconnected regtest node.
fn typed(frame: &mut SerializedFrame) -> Option<MiningDeviceMessages<'_>> {
    let header = frame.header();
    let msg = MiningDeviceMessages::try_from((header.msg_type(), frame.payload())).ok()?;
    if header.ext_type_without_channel_msg() != 0
        || header.channel_msg() != msg.channel_bit()
        || header.payload_length() != msg.get_size()
        || header.msg_type() != msg.message_type()
    {
        return None;
    }
    Some(msg)
}

#[no_mangle]
unsafe extern "C" fn client_send(
    peer: *mut Client,
    data: *const u8,
    len: usize,
    raw: i32,
    wire: *mut u8,
    cap: usize,
) -> i32 {
    checked(|| {
        let c = peer.as_mut()?;
        let mut frame =
            SerializedFrame::from_bytes(slice::from_raw_parts(data, len).to_vec()).ok()?;
        let bytes = if raw == 0 {
            let msg: MessageFrame<_> = typed(&mut frame)?.try_into().ok()?;
            c.encoder.encode_transport(msg, c.tx.as_mut()?).ok()?
        } else {
            c.encoder.encode_transport(frame, c.tx.as_mut()?).ok()?
        };
        if bytes.len() > cap {
            return None;
        }
        ptr::copy_nonoverlapping(bytes.as_ptr(), wire, bytes.len());
        Some(bytes.len() as i32)
    })
}

#[no_mangle]
unsafe extern "C" fn client_receive(
    peer: *mut Client,
    input: *const u8,
    len: usize,
    data: *mut u8,
    cap: usize,
) -> i32 {
    checked(|| {
        let c = peer.as_mut()?;
        if len != c.decoder.read_len() {
            return None;
        }
        c.decoder
            .read_buf()
            .copy_from_slice(slice::from_raw_parts(input, len));
        c.decoder.advance(len).ok()?;
        match c.decoder.next_transport_frame(c.rx.take()?).ok()? {
            Decrypted::Incomplete(rx) => {
                c.rx = Some(rx);
                Some(-(c.decoder.read_len() as i32))
            }
            Decrypted::Frame(mut frame, rx) => {
                c.rx = Some(rx);
                typed(&mut frame)?;
                let raw = frame.as_bytes();
                if raw.len() > cap {
                    return None;
                }
                ptr::copy_nonoverlapping(raw.as_ptr(), data, raw.len());
                Some(raw.len() as i32)
            }
        }
    })
}
