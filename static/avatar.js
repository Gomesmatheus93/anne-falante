// Ane ao vivo — parte visual: fundo, anéis reativos ao áudio e a avatar animada.
// Lê o estado global `est` (definido em app.js). Sem sincronização labial real: o queixo
// acompanha o volume da voz, e a cabeça respira/balança conforme o estado.
"use strict";

(() => {
  const CORES = {
    ociosa:   [124, 77, 255],   // roxo Alle
    ouvindo:  [45, 226, 196],   // verde-água
    pensando: [255, 138, 31],   // laranja Alle
    falando:  [120, 140, 255],  // azul-violeta
  };
  const TAM_FOTO = { w: 1080, h: 1350 };

  const fundo = document.getElementById("fundo");
  const aneis = document.getElementById("aneis");
  const caixa = document.getElementById("avatar");
  const cfx = fundo.getContext("2d");
  const cax = aneis.getContext("2d");

  let cfg = { foto: null, boca: null, centro_aneis: null, videos: {}, rastros: {} };
  let foto = null, canvasFoto = null, ctxFoto = null;
  // Modo vídeo: os <video> ficam escondidos e são desenhados num canvas (permite abrir a boca por cima).
  let videos = null, videoAtual = null, videoAnterior = null, srcAtual = null, trocaEm = 0;
  let canvasVideo = null, ctxVideo = null;
  const rastros = {};            // src do vídeo -> { fps, escala, pontos: [[x, y], ...] } (rastrear_boca.py)
  // "volume": ao falar, usa o vídeo ociosa + boca abrindo com o volume real da voz (sincronizado)
  // "video":  ao falar, usa o vídeo falando.webm (boca mexe, mas não acompanha as palavras)
  let modoBoca = localStorage.getItem("ane.boca") || null;

  // valores suavizados
  const s = { cor: [...CORES.ociosa], energia: 0, abertura: 0, inclina: 0, sobe: 0, zoom: 1, giro: 0 };
  const particulas = Array.from({ length: 70 }, () => novaParticula(true));
  const bufAne = new Uint8Array(128), bufMic = new Uint8Array(128);

  function novaParticula(inicio) {
    return { x: Math.random(), y: inicio ? Math.random() : 1.05, v: 0.0004 + Math.random() * 0.0012,
             r: 0.6 + Math.random() * 1.8, a: 0.15 + Math.random() * 0.45, f: Math.random() * 6.28 };
  }

  const lerp = (a, b, t) => a + (b - a) * t;

  function redimensionar() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    for (const c of [fundo, aneis]) {
      c.width = Math.round(innerWidth * dpr);
      c.height = Math.round(innerHeight * dpr);
    }
  }
  addEventListener("resize", redimensionar);
  redimensionar();

  // ---------------- carregamento da avatar ----------------
  async function carregar() {
    try {
      cfg = await (await fetch("/api/avatar", { cache: "no-store" })).json();
    } catch { /* segue com o padrão */ }

    if (cfg.videos && Object.keys(cfg.videos).length) {
      // Um <video> por arquivo, carregado UMA vez: a troca de estado só dá play/pause.
      videos = {};
      for (const src of new Set(Object.values(cfg.videos))) {
        const v = document.createElement("video");
        v.muted = true; v.loop = true; v.playsInline = true; v.preload = "auto";
        v.className = "fonte";
        v.src = src;
        caixa.appendChild(v);
        videos[src] = v;
      }
      for (const [src, url] of Object.entries(cfg.rastros || {})) {
        try { rastros[src] = await (await fetch(url, { cache: "no-store" })).json(); } catch { /* sem rastro */ }
      }
      if (!modoBoca) modoBoca = cfg.falando_modo || (rastros[cfg.videos.ociosa] ? "volume" : "video");
      TAM_FOTO.w = 720; TAM_FOTO.h = 1280;   // até o primeiro vídeo informar o tamanho real
      canvasVideo = document.createElement("canvas");
      canvasVideo.width = TAM_FOTO.w;
      canvasVideo.height = TAM_FOTO.h;
      canvasVideo.className = "camada";
      ctxVideo = canvasVideo.getContext("2d");
      caixa.appendChild(canvasVideo);
      document.body.classList.add("modo-video");
      trocarVideo("ociosa");
    } else if (cfg.foto) {
      foto = new Image();
      foto.src = cfg.foto;
      await foto.decode().catch(() => {});
      TAM_FOTO.w = foto.naturalWidth || TAM_FOTO.w;
      TAM_FOTO.h = foto.naturalHeight || TAM_FOTO.h;
      canvasFoto = document.createElement("canvas");
      canvasFoto.width = TAM_FOTO.w;
      canvasFoto.height = TAM_FOTO.h;
      canvasFoto.className = "camada";
      ctxFoto = canvasFoto.getContext("2d");
      caixa.appendChild(canvasFoto);
    } else {
      caixa.classList.add("sem-avatar");
    }
    caixa.style.aspectRatio = `${TAM_FOTO.w} / ${TAM_FOTO.h}`;
    document.body.classList.add("avatar-pronta");
    requestAnimationFrame(desenhar);
  }

  const usaVolume = () => modoBoca === "volume" && !!rastros[cfg.videos.ociosa];

  function srcPara(estado) {
    if (estado === "falando" && usaVolume()) return cfg.videos.ociosa;   // mesmo vídeo: sem troca ao falar
    return cfg.videos[estado] || cfg.videos.ociosa || Object.values(cfg.videos)[0];
  }

  function trocarVideo(estado) {
    const src = srcPara(estado);
    if (!src || src === srcAtual) return;
    srcAtual = src;
    if (videoAnterior && videoAnterior !== videoAtual) videoAnterior.pause();
    videoAnterior = videoAtual;
    videoAtual = videos[src];
    // O vídeo falando.webm começa com ~0,5 s de boca parada (igual à foto): pula direto para a fala.
    const inicio = estado === "falando" ? (cfg.video_falando_inicio ?? 0.5) : 0;
    try { videoAtual.currentTime = inicio; } catch { /* ainda carregando */ }
    videoAtual.play().catch(() => {});
    trocaEm = performance.now();
  }

  // Tecla V: alterna entre boca sincronizada pelo volume e o vídeo falando.webm (para comparar).
  addEventListener("keydown", (e) => {
    if (e.code !== "KeyV" || e.repeat || !videos) return;
    if (!rastros[cfg.videos.ociosa]) { aviso("Sem rastreamento da boca: rode rastrear_boca.py"); return; }
    modoBoca = modoBoca === "volume" ? "video" : "volume";
    localStorage.setItem("ane.boca", modoBoca);
    srcAtual = null;                       // força reavaliar o vídeo do estado atual
    aviso(modoBoca === "volume" ? "Boca: sincronizada com a voz" : "Boca: vídeo de fala gravado");
  });

  // Informações para o painel D e o log de diagnóstico.
  window.infoVideo = () => {
    if (!videoAtual) return null;
    const q = videoAtual.getVideoPlaybackQuality ? videoAtual.getVideoPlaybackQuality() : {};
    return {
      video: videoAtual.src.split("/").pop(), tempo: +videoAtual.currentTime.toFixed(2),
      tocando: !videoAtual.paused, pronto: videoAtual.readyState, boca: modoBoca,
      quadros: q.totalVideoFrames, perdidos: q.droppedVideoFrames,
    };
  };

  function desenharVideo(falando) {
    const ctx = ctxVideo;
    const agora = performance.now();
    if (videoAtual.paused) videoAtual.play().catch(() => {});   // voltando do avatar ao vivo
    if (videoAtual.readyState < 2) trocaEm = agora;          // só começa a transição com quadro pronto
    if (videoAtual.videoWidth && videoAtual.videoWidth !== canvasVideo.width) {
      canvasVideo.width = TAM_FOTO.w = videoAtual.videoWidth;
      canvasVideo.height = TAM_FOTO.h = videoAtual.videoHeight;
      caixa.style.aspectRatio = `${TAM_FOTO.w} / ${TAM_FOTO.h}`;
    }
    const w = canvasVideo.width, h = canvasVideo.height;
    const k = Math.min(1, (agora - trocaEm) / 300);          // transição suave entre vídeos

    ctx.clearRect(0, 0, w, h);
    if (videoAnterior && k < 1 && videoAnterior.readyState >= 2) {
      ctx.globalAlpha = 1;
      ctx.drawImage(videoAnterior, 0, 0, w, h);
    }
    if (videoAtual.readyState >= 2) {
      ctx.globalAlpha = videoAnterior ? k : 1;
      ctx.drawImage(videoAtual, 0, 0, w, h);
    }
    ctx.globalAlpha = 1;
    if (k >= 1 && videoAnterior) { if (videoAnterior !== videoAtual) videoAnterior.pause(); videoAnterior = null; }

    // boca sincronizada: abre o queixo no ponto rastreado DESTE quadro, conforme o volume
    const abertura = calcularAbertura(falando && usaVolume());
    const r = rastros[srcAtual];
    if (r && cfg.boca && abertura >= 0.02 && videoAtual.readyState >= 2) {
      const i = Math.floor(videoAtual.currentTime * r.fps) % r.pontos.length;
      const [x, y] = r.pontos[i];
      const e = r.escala, b = cfg.boca;
      abrirBoca(ctx, videoAtual, {
        x, y, largura: b.largura * e, curva: (b.curva || 0) * e,
        queixo_largura: b.queixo_largura * e, queixo_altura: b.queixo_altura * e,
      }, abertura * b.abertura_max * e);
    }
  }

  // ---------------- desenho ----------------
  function nivelEspectro(analisador, buf) {
    if (!analisador) return null;
    analisador.getByteFrequencyData(buf);
    return buf;
  }

  function desenhar(tms) {
    const t = tms / 1000;
    const estado = est.visual;
    const falando = estado === "falando";
    const ouvindo = estado === "ouvindo";

    // energia: voz dela quando fala; a sua quando ouve
    const alvoEnergia = falando ? Math.min(1, est.nivelAne * 7) : ouvindo ? Math.min(1, est.nivelMic * 6) : 0;
    s.energia = lerp(s.energia, alvoEnergia, alvoEnergia > s.energia ? 0.45 : 0.12);
    const alvoCor = CORES[estado] || CORES.ociosa;
    for (let i = 0; i < 3; i++) s.cor[i] = lerp(s.cor[i], alvoCor[i], 0.06);
    document.documentElement.style.setProperty("--energia", s.energia.toFixed(3));   // brilho do painel ao vivo

    if (videos && cfg.videos) trocarVideo(estado);

    desenharFundo(t);
    const geo = geometria();
    desenharAneis(t, geo, falando, ouvindo, estado === "pensando");
    const simli = document.body.classList.contains("modo-ao-vivo");
    if (!simli) {
      if (ctxFoto) desenharFoto(t, falando);
      if (ctxVideo && videoAtual) desenharVideo(falando);
    } else if (videoAtual && !videoAtual.paused) {
      videoAtual.pause();                      // avatar ao vivo na tela: poupa o processador
    }
    animarCaixa(t, estado);
    requestAnimationFrame(desenhar);
  }

  function geometria() {
    const dpr = fundo.width / innerWidth;
    const quadro = document.body.classList.contains("modo-ao-vivo") && document.querySelector(".quadro-vivo.em-uso");
    if (quadro) {   // avatar ao vivo: painel retangular (o brilho em volta vem do CSS)
      const q = quadro.getBoundingClientRect();
      return { dpr, painel: true, cx: (q.left + q.width / 2) * dpr, cy: (q.top + q.height / 2) * dpr,
               raio: (q.width / 2) * dpr };
    }
    const r = caixa.getBoundingClientRect();
    const esc = r.height / TAM_FOTO.h;
    const c = cfg.centro_aneis || { x: TAM_FOTO.w / 2, y: TAM_FOTO.h * 0.45 };
    return {
      dpr,
      cx: (r.left + c.x * esc) * dpr,
      cy: (r.top + c.y * esc) * dpr,
      raio: r.height * 0.34 * dpr,
    };
  }

  function rgba(c, a) { return `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`; }

  function desenharFundo(t) {
    const w = fundo.width, h = fundo.height;
    const g = cfx.createRadialGradient(w / 2, h * 0.42, 0, w / 2, h * 0.42, Math.max(w, h) * 0.75);
    g.addColorStop(0, "#121735");
    g.addColorStop(0.55, "#080b1c");
    g.addColorStop(1, "#03040a");
    cfx.fillStyle = g;
    cfx.fillRect(0, 0, w, h);

    // piso em grade (perspectiva)
    cfx.save();
    cfx.strokeStyle = rgba(s.cor, 0.07);
    cfx.lineWidth = 1;
    const horizonte = h * 0.72;
    for (let i = 0; i < 14; i++) {
      const p = ((i + (t * 0.25) % 1) / 14);
      const y = horizonte + (h - horizonte) * p * p;
      cfx.beginPath(); cfx.moveTo(0, y); cfx.lineTo(w, y); cfx.stroke();
    }
    for (let i = -12; i <= 12; i++) {
      cfx.beginPath();
      cfx.moveTo(w / 2 + i * w * 0.02, horizonte);
      cfx.lineTo(w / 2 + i * w * 0.16, h);
      cfx.stroke();
    }
    cfx.restore();

    // partículas
    for (const p of particulas) {
      p.y -= p.v * (1 + s.energia * 3);
      p.f += 0.01;
      if (p.y < -0.05) Object.assign(p, novaParticula(false));
      const x = (p.x + Math.sin(p.f) * 0.01) * w;
      cfx.fillStyle = rgba(s.cor, p.a * (0.6 + s.energia * 0.6));
      cfx.beginPath();
      cfx.arc(x, p.y * h, p.r * (fundo.width / innerWidth), 0, 6.283);
      cfx.fill();
    }
  }

  function desenharAneis(t, geo, falando, ouvindo, pensando) {
    const { cx, cy, raio, dpr } = geo;
    cax.clearRect(0, 0, aneis.width, aneis.height);

    // brilho
    const brilho = cax.createRadialGradient(cx, cy, raio * 0.2, cx, cy, raio * 1.9);
    brilho.addColorStop(0, rgba(s.cor, 0.22 + s.energia * 0.25));
    brilho.addColorStop(0.5, rgba(s.cor, 0.07 + s.energia * 0.08));
    brilho.addColorStop(1, rgba(s.cor, 0));
    cax.fillStyle = brilho;
    cax.fillRect(cx - raio * 2, cy - raio * 2, raio * 4, raio * 4);
    if (geo.painel) return;   // painel ao vivo: só o brilho de fundo (anéis ficariam atrás do vídeo)

    // barras de espectro (áudio real)
    const espectro = falando ? nivelEspectro(est.analisadorAne, bufAne)
                   : ouvindo ? nivelEspectro(est.analisadorMic, bufMic) : null;
    const N = 96;
    cax.lineCap = "round";
    cax.lineWidth = 2.2 * dpr;
    for (let i = 0; i < N; i++) {
      const ang = (i / N) * Math.PI * 2 - Math.PI / 2 + t * 0.05;
      const espelho = i < N / 2 ? i : N - 1 - i;           // simétrico
      let v = espectro ? espectro[4 + Math.floor(espelho * 1.1)] / 255 : 0;
      v = v * v;
      const ocioso = 0.04 + 0.03 * Math.sin(t * 1.3 + i * 0.4);
      const comp = raio * (0.03 + Math.max(ocioso, v * 0.32));
      const r0 = raio * 1.04;
      cax.strokeStyle = rgba(s.cor, 0.35 + v * 0.6);
      cax.beginPath();
      cax.moveTo(cx + Math.cos(ang) * r0, cy + Math.sin(ang) * r0);
      cax.lineTo(cx + Math.cos(ang) * (r0 + comp), cy + Math.sin(ang) * (r0 + comp));
      cax.stroke();
    }

    // anel principal pulsando com a energia
    cax.lineWidth = (1.5 + s.energia * 3) * dpr;
    cax.strokeStyle = rgba(s.cor, 0.55 + s.energia * 0.4);
    cax.shadowColor = rgba(s.cor, 0.9);
    cax.shadowBlur = (10 + s.energia * 30) * dpr;
    cax.beginPath();
    cax.arc(cx, cy, raio * (0.98 + s.energia * 0.05 + 0.01 * Math.sin(t * 1.6)), 0, 6.283);
    cax.stroke();
    cax.shadowBlur = 0;

    // arcos girando (mais rápidos ao pensar)
    s.giro += pensando ? 0.045 : 0.006 + s.energia * 0.02;
    cax.lineWidth = 1.5 * dpr;
    const arcos = [[1.22, 1, 0.35], [1.36, -0.7, 0.22], [1.5, 0.45, 0.13]];
    for (const [k, vel, a] of arcos) {
      cax.strokeStyle = rgba(s.cor, a + (pensando ? 0.25 : 0));
      cax.setLineDash([raio * 0.18, raio * 0.12]);
      cax.lineDashOffset = -s.giro * vel * raio;
      cax.beginPath();
      cax.arc(cx, cy, raio * k, 0, 6.283);
      cax.stroke();
    }
    cax.setLineDash([]);
  }

  // Nível da voz no instante em que o som está SAINDO da caixa (compensa a latência de saída).
  function nivelNaSaida() {
    const h = est.historicoNivel;
    if (!h || !h.length) return 0;
    const ctx = est.ctxRep;
    const latSeg = ctx ? (ctx.outputLatency || 0) + (ctx.baseLatency || 0) : 0;
    const lat = (latSeg > 0 ? latSeg * 1000 : 40) + (cfg.boca_atraso_ms || 0);
    const alvoT = performance.now() - lat;
    for (let i = h.length - 1; i >= 0; i--) if (h[i][0] <= alvoT) return h[i][1];
    return 0;
  }

  // Abertura do queixo (0 a 1): envelope de sílabas — abre rápido (~35 ms) e fecha mais devagar
  // (~110 ms), como uma boca de verdade; tira o tremido do volume bruto.
  let ultimoQuadro = performance.now();
  function calcularAbertura(ativo) {
    const agora = performance.now();
    const dt = Math.min(0.1, (agora - ultimoQuadro) / 1000);
    ultimoQuadro = agora;
    const nivel = ativo ? nivelNaSaida() : 0;
    s.envelope = s.envelope || 0;
    const tau = nivel > s.envelope ? 0.035 : 0.11;
    s.envelope += (nivel - s.envelope) * (1 - Math.exp(-dt / tau));
    s.abertura = Math.pow(Math.min(1, Math.max(0, (s.envelope - 0.012) / 0.075)), 0.8);
    return s.abertura;
  }

  function desenharFoto(t, falando) {
    const ctx = ctxFoto;
    ctx.clearRect(0, 0, TAM_FOTO.w, TAM_FOTO.h);
    ctx.drawImage(foto, 0, 0);
    const abertura = calcularAbertura(falando);
    if (cfg.boca && abertura >= 0.02) abrirBoca(ctx, foto, cfg.boca, abertura * cfg.boca.abertura_max);
  }

  // Abre a boca: desce lábio inferior e queixo (em faixas finas) e mostra o interior escuro.
  // `fonte` = foto ou vídeo; `b` = posição/tamanho da boca nas coordenadas da fonte; `abre` em px.
  function abrirBoca(ctx, fonte, b, abre) {
    const meiaBoca = b.largura / 2;
    const curva = b.curva || 0;                // quanto os cantos do sorriso ficam acima do centro
    const fundoQueixo = b.y + b.queixo_altura; // linha fixa (não se move)

    // linha entre os lábios, seguindo o sorriso
    const linha = (x) => {
      const u = Math.min(1, Math.abs((x - b.x) / meiaBoca));
      return b.y - curva * u * u;
    };
    // quanto cada coluna abre: formato de lábio, máximo no centro e ZERO nos cantos da boca.
    // Fora da boca nada se mexe (antes o queixo descia mais largo que a fresta e duplicava o lábio).
    const desloc = (x) => {
      const u = (x - b.x) / meiaBoca;
      return Math.abs(u) >= 1 ? 0 : abre * Math.pow(1 - u * u, 0.9);
    };

    // 1) lábio inferior + queixo descem: cada faixa [linha, base] é comprimida em [linha + d, base]
    const FAIXA = 2;
    for (let x = Math.floor(b.x - meiaBoca); x < b.x + meiaBoca; x += FAIXA) {
      const xc = x + FAIXA / 2;
      const d = desloc(xc);
      if (d < 0.2) continue;
      const topo = linha(xc);
      const alt = fundoQueixo - topo;
      ctx.drawImage(fonte, x, topo, FAIXA, alt, x, topo + d, FAIXA, alt - d);
    }

    // 2) interior da boca exatamente no espaço aberto [linha, linha + d] (bordas suaves)
    ctx.save();
    ctx.filter = "blur(0.8px)";
    const g = ctx.createLinearGradient(0, b.y - 2, 0, b.y + abre);
    g.addColorStop(0, "rgba(52, 16, 20, 0.96)");
    g.addColorStop(1, "rgba(28, 6, 9, 0.96)");
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.moveTo(b.x - meiaBoca, linha(b.x - meiaBoca));
    for (let x = -meiaBoca; x <= meiaBoca; x += 2) ctx.lineTo(b.x + x, linha(b.x + x));
    for (let x = meiaBoca; x >= -meiaBoca; x -= 2) ctx.lineTo(b.x + x, linha(b.x + x) + desloc(b.x + x));
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  function animarCaixa(t, estado) {
    // alvo de postura por estado
    const alvo = {
      ociosa:   { inclina: 0,    sobe: 0,  zoom: 1 },
      ouvindo:  { inclina: -1.4, sobe: -4, zoom: 1.018 },
      pensando: { inclina: 1.2,  sobe: -2, zoom: 1.005 },
      falando:  { inclina: 0,    sobe: -2, zoom: 1.01 },
    }[estado] || { inclina: 0, sobe: 0, zoom: 1 };
    s.inclina = lerp(s.inclina, alvo.inclina, 0.04);
    s.sobe = lerp(s.sobe, alvo.sobe, 0.05);
    s.zoom = lerp(s.zoom, alvo.zoom, 0.05);

    if (videos) { caixa.style.transform = ""; return; }

    const respira = Math.sin(t * 2 * Math.PI * 0.22);
    let giro = s.inclina + 0.45 * Math.sin(t * 0.37) + 0.25 * Math.sin(t * 0.71 + 1);
    let dx = 4 * Math.sin(t * 0.23);
    let dy = s.sobe - respira * 2.5;
    if (estado === "falando") {          // acenos sutis acompanhando a fala
      giro += s.energia * 1.3 * Math.sin(t * 4.7);
      dy -= s.energia * 5 * (0.5 + 0.5 * Math.sin(t * 7.3));
      dx += s.energia * 3 * Math.sin(t * 2.9);
    }
    caixa.style.transform =
      `translate(${dx.toFixed(2)}px, ${dy.toFixed(2)}px) rotate(${giro.toFixed(3)}deg) ` +
      `scale(${s.zoom.toFixed(4)}, ${(s.zoom * (1 + respira * 0.005)).toFixed(4)})`;
  }

  carregar();
})();
