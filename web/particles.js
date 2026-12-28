'use strict';

// A small perspective projection for the decorative network. Camera movement
// changes only the projection, never the physical distance between particles.
(() => {
  let sky = document.getElementById('particles');
  const toggle = document.getElementById('motion');
  let drawBatch,
    triedGPU = false;
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  const points = [];
  const turn = Math.PI * 2;
  let width = 0,
    height = 0,
    padding = 0;
  let cameraX = 0,
    cameraY = 0,
    aimX = 0,
    aimY = 0;
  let elapsed = 0,
    frame = 0,
    previous = 0,
    next = 0;
  let enabled = true;

  // Both renderers use the same scene. Each link stores two endpoints,
  // thickness and opacity. Points use x2 for opacity and the last pair
  // for -radius and depth.
  const maxPoints = 400;
  const linkLimit = maxPoints * 12 * 6;
  const batch = new Float32Array(linkLimit + maxPoints * 6);
  let used = 0;
  function add(x, y, x2, y2, weight, value) {
    batch[used++] = x;
    batch[used++] = y;
    batch[used++] = x2;
    batch[used++] = y2;
    batch[used++] = weight;
    batch[used++] = value;
  }

  // Dim the network behind the text. Applying this only to visible shapes
  // avoids compositing a full-screen CSS mask on every frame.
  function fade(x) {
    const side = Math.abs(x / width - 0.5);
    return width < 600
      ? 0.16 + 0.9 * Math.min(0.5, side)
      : Math.min(1, 0.14 + side * 0.4 + Math.max(0, side - 0.31) * 4.2);
  }

  function gpuRenderer(gl) {
    // A single instanced draw covers both shapes. Expand links to quads so
    // their edges stay smooth even on devices limited to one-pixel GL lines.
    const program = gl.createProgram();
    function shader(type, source) {
      const part = gl.createShader(type);
      gl.shaderSource(part, source);
      gl.compileShader(part);
      gl.attachShader(program, part);
      gl.deleteShader(part);
    }
    shader(
      gl.VERTEX_SHADER,
      `#version 300 es
      layout(location=0) in vec4 ends;
      layout(location=1) in vec2 style;
      uniform vec3 view;
      out vec2 local;
      flat out vec3 paint;
      void main(){
        vec2 corner=vec2(gl_VertexID & 1, gl_VertexID >> 1);
        vec2 position;
        paint=vec3(style,ends.z);
        if(style.x<0.0){
          float size=-style.x*(style.y>.4 ? 5.0 : 1.0)+view.z;
          local=(corner*2.0-1.0)*size;
          position=ends.xy+local;
        }else{
          vec2 d=ends.zw-ends.xy;
          vec2 normal=vec2(-d.y,d.x)*inversesqrt(max(dot(d,d),.0001));
          float edge=(corner.y-.5)*(style.x+1.4*view.z);
          local=vec2(edge,0);
          position=mix(ends.xy,ends.zw,corner.x)+normal*edge;
        }
        gl_Position=vec4(position/view.xy*vec2(2,-2)+vec2(-1,1),0,1);
      }`,
    );
    shader(
      gl.FRAGMENT_SHADER,
      `#version 300 es
      precision highp float;
      uniform vec3 view;
      in vec2 local;
      flat in vec3 paint;
      out vec4 pixel;
      void main(){
        float aa=.7*view.z;
        float alpha;
        vec3 rgb;
        if(paint.x<0.0){
          float r=-paint.x;
          float distanceToCenter=length(local);
          float core=1.0-smoothstep(r-aa,r+aa,distanceToCenter);
          float halo=max(0.0,1.0-distanceToCenter/(5.0*r));
          float glow=max(0.0,paint.y-.4)*.48*halo*halo*halo;
          alpha=mix(glow,.25+.63*paint.y,core)*paint.z;
          rgb=mix(vec3(.53,.72,.96),vec3(.65,.85,1),paint.y);
        }else{
          alpha=paint.y*(1.0-smoothstep(.5*paint.x-aa,.5*paint.x+aa,abs(local.x)));
          rgb=vec3(.56,.75,1);
        }
        pixel=vec4(rgb*alpha,alpha);
      }`,
    );
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      gl.deleteProgram(program);
      return null;
    }
    gl.useProgram(program);
    const view = gl.getUniformLocation(program, 'view');
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, batch.byteLength, gl.DYNAMIC_DRAW);
    gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 24, 0);
    gl.vertexAttribPointer(1, 2, gl.FLOAT, false, 24, 16);
    for (const attribute of [0, 1]) {
      gl.enableVertexAttribArray(attribute);
      gl.vertexAttribDivisor(attribute, 1);
    }
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    return () => {
      gl.viewport(0, 0, sky.width, sky.height);
      gl.uniform3f(view, width, height, width / sky.width);
      gl.clear(gl.COLOR_BUFFER_BIT);
      if (!used) return;
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, batch, 0, used);
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, used / 6);
    };
  }

  function canvasRenderer(ctx) {
    const halo = document.createElement('canvas');
    halo.width = halo.height = 48;
    const light = halo.getContext('2d');
    const glow = light.createRadialGradient(24, 24, 0, 24, 24, 24);
    glow.addColorStop(0, '#9edcff8c');
    glow.addColorStop(0.28, '#81c1ff36');
    glow.addColorStop(1, '#66abff00');
    light.fillStyle = glow;
    light.fillRect(0, 0, 48, 48);
    return () => {
      ctx.setTransform(sky.width / width, 0, 0, sky.height / height, 0, 0);
      ctx.clearRect(0, 0, width, height);
      ctx.strokeStyle = '#90bffe';
      for (let pos = 0; pos < used; pos += 6) {
        const x = batch[pos],
          y = batch[pos + 1],
          weight = batch[pos + 4],
          value = batch[pos + 5];
        if (weight > 0) {
          ctx.lineWidth = weight;
          ctx.globalAlpha = value;
          ctx.beginPath();
          ctx.moveTo(x, y);
          ctx.lineTo(batch[pos + 2], batch[pos + 3]);
          ctx.stroke();
        } else {
          const opacity = batch[pos + 2];
          if (value > 0.4) {
            const r = -weight * 5;
            ctx.globalAlpha = (value - 0.4) * 0.92 * opacity;
            ctx.drawImage(halo, x - r, y - r, 2 * r, 2 * r);
          }
          ctx.globalAlpha = (0.25 + 0.63 * value) * opacity;
          ctx.fillStyle = value > 0.72 ? '#a2d6ff' : '#89b8f6';
          ctx.beginPath();
          ctx.arc(x, y, -weight, 0, turn);
          ctx.fill();
        }
      }
      ctx.globalAlpha = 1;
    };
  }

  // Context types are fixed for the lifetime of a canvas. Keep the scene
  // when switching from a static view to WebGL or recovering from GPU loss.
  function install(canvas, type, draw) {
    sky.replaceWith(canvas);
    sky = canvas;
    drawBatch = draw;
    sky.dataset.renderer = type;
    resize();
  }

  function useCanvas() {
    const canvas = sky.cloneNode(false);
    const ctx = canvas.getContext('2d');
    if (!ctx) {
      cancelAnimationFrame(frame);
      frame = 0;
      toggle.hidden = true;
      drawBatch = () => {};
      return;
    }
    install(canvas, '2d', canvasRenderer(ctx));
  }
  function tryGPU() {
    triedGPU = true;
    const canvas = sky.cloneNode(false);
    let draw;
    try {
      const gl = canvas.getContext('webgl2', {
        depth: false,
        stencil: false,
        antialias: false,
        powerPreference: 'low-power',
        failIfMajorPerformanceCaveat: true,
      });
      draw = gl && gpuRenderer(gl);
    } catch {
      // Some browsers refuse access to an accelerated context.
      return;
    }
    if (!draw) return;
    canvas.addEventListener('webglcontextlost', useCanvas, { once: true });
    install(canvas, 'webgl2', draw);
  }

  function particle() {
    const z = 0.72 + Math.random() * 0.94;
    const angle = Math.random() * turn;
    const speed = 6 + Math.random() * 12;
    return {
      // Inverse-project the initial position so the field starts evenly populated.
      x: (Math.random() - 0.5) * (width + padding * 2) * z,
      y: (Math.random() - 0.5) * (height + padding * 2) * z,
      z,
      vx: Math.cos(angle) * speed,
      vy: Math.sin(angle) * speed,
      phase: Math.random() * turn,
      rate: 0.08 + 0.13 * Math.random(),
      radius: 1.25 + Math.random() * 1.15,
      sx: 0,
      sy: 0,
      depth: z,
      scale: 1,
      near: 0,
    };
  }

  function project(dt) {
    const follow = 1 - Math.exp(-dt * 4.1);
    cameraX += (aimX - cameraX) * follow;
    cameraY += (aimY + 42 * Math.tanh(window.scrollY / height) - cameraY) * follow;
    const eyeX = cameraX + Math.sin(elapsed * 0.16) * 14;
    const eyeY = cameraY + Math.sin(elapsed * 0.21) * 10;
    for (const p of points) {
      const phase = p.phase + p.rate * elapsed;
      p.x += (p.vx + 3 * Math.sin(phase)) * dt;
      p.y += (p.vy + 3 * Math.cos(phase)) * dt;
      p.depth = p.z + 0.07 * Math.sin(phase);
      p.scale = 1 / p.depth;
      p.near = (1.73 - p.depth) / 1.08;

      // The camera pivots about the plane at depth 1. Foreground and
      // background therefore travel at different speeds and in opposite
      // directions when the pointer moves. Wrap beyond the longest link.
      p.sx = width / 2 + (p.x - eyeX) * p.scale + eyeX;
      p.sy = height / 2 + (p.y - eyeY) * p.scale + eyeY;
      if (p.sx < -padding || p.sx > width + padding) {
        const shift = (p.sx < 0 ? 1 : -1) * (width + 2 * padding);
        p.x += shift * p.depth;
        p.sx += shift;
      }
      if (p.sy < -padding || p.sy > height + padding) {
        const shift = (p.sy < 0 ? 1 : -1) * (height + 2 * padding);
        p.y += shift * p.depth;
        p.sy += shift;
      }
    }
  }

  function paint(dt) {
    project(dt);
    used = 0;
    const reach = width < 600 ? 132 : 184;
    // Sorting projected x bounds neighbor searches. A depth term keeps
    // unrelated layers from linking every time they cross on screen.
    points.sort((a, b) => a.sx - b.sx);
    for (let i = 0; i < points.length; i++) {
      const a = points[i];
      if (a.sx > width) break;
      for (let j = i + 1; j < points.length; j++) {
        const b = points[j];
        const dx = b.sx - a.sx;
        if (dx > padding) break;
        if (b.sx < 0 || (a.sy < 0 && b.sy < 0) || (a.sy > height && b.sy > height)) continue;
        const dy = b.sy - a.sy;
        const dz = (a.depth - b.depth) * reach * 0.68;
        const near = (a.near + b.near) * 0.5;
        const limit = reach * (0.75 + 0.4 * near);
        const strength = 1 - (dx * dx + dy * dy + dz * dz) / (limit * limit);
        if (strength <= 0) continue;
        const alpha = (0.18 + 0.4 * near) * strength * (0.38 + 0.62 * strength) * fade((a.sx + b.sx) * 0.5);
        if (alpha >= 0.004 && used < linkLimit) add(a.sx, a.sy, b.sx, b.sy, 0.62 + 0.62 * near, alpha);
      }
    }
    for (const p of points) {
      if (p.sx < -20 || p.sx > width + 20 || p.sy < -20 || p.sy > height + 20) continue;
      add(p.sx, p.sy, fade(p.sx), 0, -p.radius * p.scale, p.near);
    }
    drawBatch();
  }

  function resize() {
    const w = Math.max(1, sky.clientWidth);
    const h = Math.max(1, sky.clientHeight);
    const ratio = Math.min(window.devicePixelRatio || 1, 2, Math.sqrt(3200000 / (w * h)));
    sky.width = Math.round(w * ratio);
    sky.height = Math.round(h * ratio);
    const pad = w < 600 ? 156 : 216;
    for (const p of points) {
      p.x *= (w + 2 * pad) / (width + 2 * padding);
      p.y *= (h + 2 * pad) / (height + 2 * padding);
    }
    width = w;
    height = h;
    padding = pad;
    const count = Math.min(maxPoints, Math.ceil(((w + 2 * pad) * (h + 2 * pad)) / (w < 600 ? 6300 : 8800)));
    if (points.length > count) {
      // The points are sorted left to right. Keep a sample across the field.
      const stride = points.length / count;
      for (let i = 0; i < count; i++) points[i] = points[Math.floor((i + 0.5) * stride)];
      points.length = count;
    }
    while (points.length < count) points.push(particle());
    paint(0);
  }

  function tick(t) {
    const interval = 1000 / (width < 600 ? 24 : 30);
    if (t >= next - 0.75) {
      const dt = previous ? Math.min((t - previous) / 1000, 0.1) : 0;
      elapsed += dt;
      previous = t;
      next = Math.max(next + interval, t + interval * 0.5);
      paint(dt);
    }
    frame = requestAnimationFrame(tick);
  }
  function sync() {
    cancelAnimationFrame(frame);
    frame = 0;
    previous = next = 0;
    const animate = enabled && !reduced.matches;
    toggle.setAttribute('aria-pressed', String(animate));
    if (animate && !document.hidden && !triedGPU) tryGPU();
    if (!drawBatch) useCanvas();
    if (animate && !document.hidden && !toggle.hidden) frame = requestAnimationFrame(tick);
  }

  try {
    enabled = localStorage.getItem('pp-motion') !== 'off';
  } catch {
    /* Storage is optional. */
  }
  toggle.onclick = () => {
    enabled = !enabled;
    try {
      localStorage.setItem('pp-motion', enabled ? 'on' : 'off');
    } catch {
      /* Session only. */
    }
    sync();
  };
  window.addEventListener(
    'pointermove',
    (e) => {
      if (!frame || e.pointerType !== 'mouse') return;
      aimX = (e.clientX / width - 0.5) * 90;
      aimY = (e.clientY / height - 0.5) * 62;
    },
    { passive: true },
  );
  document.documentElement.addEventListener('pointerleave', () => {
    aimX = aimY = 0;
  });
  document.addEventListener('visibilitychange', sync);
  reduced.addEventListener('change', sync);
  window.addEventListener('resize', resize);
  sync();
})();
