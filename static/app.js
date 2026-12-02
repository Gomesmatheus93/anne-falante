// Ane ao vivo — lógica do navegador: microfone, reprodução, interrupção, controles e legenda.
// A parte visual da avatar fica em avatar.js (lê o objeto `est` daqui).
"use strict";

const LIMIAR_VOZ = 0.015;      // RMS acima disso conta como "você está falando" (estado/latência)
const CAUDA_ECO_MS = 300;      // portão anti-eco continua ativo um pouco após ela parar
const PENSANDO_MAX_MS = 8000;
const LEGENDA_SOME_MS = 5000;

const $ = (id) => document.getElementById(id);

const est = {
  ws: null,
  ctxCap: null, ctxRep: null, noRep: null, stream: null,
  analisadorAne: null, analisadorMic: null,
  analisadorAneLocal: null,   // analisador da voz tocada localmente (volta a ser usado sem avatar ao vivo)
  iniciado: false,
  pronta: false,
  modo: "auto",          // "auto" | "ptt"
  mudo: false,
  pttAtivo: false,
  tocando: false,
  fimFalaAne: 0,
  portaoAbertoAte: 0,
  ecoPortao: 0.04,
  ecoSegurarMs: 600,
  ultimaVoz: 0,
  vozServidor: false,    // o Gemini detectou que você está falando
  aguardandoAudio: true,
  pensandoDesde: 0,
  nivelMic: 0,
  micMax: 0,
  nivelAne: 0,
  historicoNivel: [],    // [[horário, rms], ...] da voz dela, para sincronizar a boca
  visual: "ociosa",      // ociosa | ouvindo | pensando | falando
  conversaAnam: false,   // Anam completo: o Anam ouve e fala, o Claude pensa (sem Gemini)
  legenda: localStorage.getItem("ane.legenda") !== "0",
  textoVoce: "", textoAne: "", legendaTimer: null,
};

// ---------------- conexão com o servidor local ----------------
function conectarServidor() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.binaryType = "arraybuffer";
  est.ws = ws;
  indicador("conectando", "Conectando...");

  ws.onopen = () => enviarJSON({ tipo: "modo", valor: est.modo });
  ws.onmessage = (e) => {
    if (e.data instanceof ArrayBuffer) return receberAudio(e.data);
    tratarMensagem(JSON.parse(e.data));
  };
  ws.onclose = () => {
    est.pronta = false;
    indicador("erro", "Servidor local desconectado — tentando de novo...");
    setTimeout(conectarServidor, 1000);
  };
}

function enviarJSON(obj) {
  if (est.ws && est.ws.readyState === WebSocket.OPEN) est.ws.send(JSON.stringify(obj));
}

function tratarMensagem(m) {
  switch (m.tipo) {
    case "config":
      est.ecoPortao = m.eco_portao;
      est.ecoSegurarMs = m.eco_segurar_ms;
      est.conversaAnam = m.conversa === "anam";
      break;
    case "estado":
      est.pronta = m.valor === "pronta";
      if (est.pronta) { indicador("ok", "Conectada"); erro(null); }
      else indicador("conectando", est.conversaAnam ? "Conectando..." : "Conectando ao Gemini...");
      break;
    case "erro":
      erro(m.mensagem);
      indicador("erro", "Erro de conexão");
      break;
    case "voz": // detecção de fala do Gemini
      est.vozServidor = m.valor === "inicio";
      // avatar ao vivo caiu (ex.: inatividade)? reconecta quando alguém volta a falar
      if (m.valor === "inicio" && window.aneSimli && !window.aneSimli.ativo()) window.aneSimli.conectar();
      if (m.valor === "inicio" && window.aneAvatar && !window.aneAvatar.ativo()) window.aneAvatar.iniciar();
      if (m.valor === "inicio" && window.aneAnam && !window.aneAnam.ativo()) window.aneAnam.conectar();
      if (m.valor === "fim") { est.pensandoDesde = performance.now(); est.aguardandoAudio = true; }
      break;
    case "avatar":       // avatar ao vivo (LiveAvatar): pronto, falhou, encerrada...
      if (window.aneAvatar) window.aneAvatar.mensagem(m);
      break;
    case "interrompida":
      limparReproducao();
      est.aguardandoAudio = true;
      break;
    case "transcricao":
      adicionarFala(m.quem, m.texto);
      break;
    case "resposta":     // pedaço da resposta do Claude: o Anam já vai falando
      if (window.aneEntrada) window.aneEntrada.disparar();
      if (window.aneAnam) window.aneAnam.falarPedaco(m.id, m.texto);
      adicionarFala("ane", m.texto);
      break;
    case "resposta_fim":
      if (window.aneAnam) window.aneAnam.fimResposta(m.id);
      fimDeTurno();
      break;
    case "turno_fim":
      est.aguardandoAudio = true;
      if (window.aneAnam) window.aneAnam.fimFala();     // fecha a fala da avatar ao vivo
      fimDeTurno();
      break;
  }
}

// ---------------- áudio ----------------
async function iniciar() {
  if (est.iniciado) return;
  est.iniciado = true;
  if (window.aneEntrada) window.aneEntrada.armar();   // Ane escondida até a primeira deixa

  est.ctxRep = new AudioContext({ sampleRate: 24000, latencyHint: "interactive" });
  let ctxCap = new AudioContext({ sampleRate: 16000, latencyHint: "interactive" });

  try {
    est.stream = await obterMicrofone(localStorage.getItem("ane.mic"));
  } catch (e) {
    erro("Não foi possível acessar o microfone. Permita o acesso no navegador e recarregue a página.");
    est.iniciado = false;
    document.body.classList.remove("iniciado");
    return;
  }

  let fonte;
  try {
    fonte = ctxCap.createMediaStreamSource(est.stream);
  } catch {
    // Alguns navegadores não aceitam 16 kHz aqui: usa a taxa nativa e o worklet reamostra.
    ctxCap.close();
    ctxCap = new AudioContext({ latencyHint: "interactive" });
    fonte = ctxCap.createMediaStreamSource(est.stream);
  }
  est.ctxCap = ctxCap;

  await ctxCap.audioWorklet.addModule("/static/audio/captura-worklet.js");
  await est.ctxRep.audioWorklet.addModule("/static/audio/reproducao-worklet.js");

  const noCap = new AudioWorkletNode(ctxCap, "captura");
  const mudoNo = ctxCap.createGain();
  mudoNo.gain.value = 0;
  fonte.connect(noCap).connect(mudoNo).connect(ctxCap.destination);
  noCap.port.onmessage = (e) => aoCapturar(e.data.pcm, e.data.rms);

  est.analisadorMic = ctxCap.createAnalyser();
  est.analisadorMic.fftSize = 256;
  est.analisadorMic.smoothingTimeConstant = 0.6;
  fonte.connect(est.analisadorMic);
  est.noCap = noCap;
  est.fonteMic = fonte;
  vigiarMicrofone(est.stream.getAudioTracks()[0]);
  listarMicrofones();

  est.noRep = new AudioWorkletNode(est.ctxRep, "reproducao", { outputChannelCount: [1] });
  est.noRep.connect(est.ctxRep.destination);
  est.analisadorAne = est.ctxRep.createAnalyser();
  est.analisadorAne.fftSize = 256;
  est.analisadorAne.smoothingTimeConstant = 0.55;
  est.noRep.connect(est.analisadorAne);
  est.analisadorAneLocal = est.analisadorAne;
  est.noRep.port.onmessage = (e) => {
    const m = e.data;
    if (m.tipo === "nivel") {
      est.nivelAne = m.rms;
      // histórico com horário: a boca usa o nível de quando o som SAI da caixa (latência de saída)
      est.historicoNivel.push([performance.now(), m.rms]);
      if (est.historicoNivel.length > 80) est.historicoNivel.shift();
    }
    else if (m.tipo === "inicio") { est.tocando = true; est.interrompidaEm = 0; }
    else if (m.tipo === "fim") { est.tocando = false; est.fimFalaAne = performance.now(); est.nivelAne = 0; }
  };

  await Promise.all([ctxCap.resume(), est.ctxRep.resume()]);
  requestAnimationFrame(quadro);
  // avatar ao vivo com boca sincronizada (o servidor decide: LiveAvatar, Simli ou nenhum)
  if (window.aneAvatar) window.aneAvatar.iniciar();
  if (window.aneSimli) window.aneSimli.conectar();
  if (window.aneAnam) window.aneAnam.conectar();

  const faixaAtual = () => est.stream.getAudioTracks()[0];
  const faixa = faixaAtual();
  const cfg = faixa.getSettings();
  enviarJSON({
    tipo: "diag", navegador: navigator.userAgent, microfone: faixa.label,
    taxa_captura: ctxCap.sampleRate, taxa_reproducao: est.ctxRep.sampleRate,
    taxa_mic: cfg.sampleRate, eco: cfg.echoCancellation, ruido: cfg.noiseSuppression, ganho: cfg.autoGainControl,
    latencia_saida_ms: Math.round(((est.ctxRep.outputLatency || 0) + (est.ctxRep.baseLatency || 0)) * 1000),
  });
  setInterval(() => {
    enviarJSON({
      tipo: "diag", mic_max: +est.micMax.toFixed(3), pronta: est.pronta, mudo: est.mudo, modo: est.modo,
      ctx_captura: est.ctxCap.state, ctx_reproducao: est.ctxRep.state, microfone: faixaAtual().label,
      faixa_ativa: faixaAtual().readyState, faixa_muda: faixaAtual().muted,
      estado: est.visual, trocas_falando: est.trocasFalando, video: window.infoVideo ? window.infoVideo() : null,
    });
    est.trocasFalando = 0;
    est.micMax = 0;
  }, 5000);
}

// ---------------- microfone: escolha do aparelho e proteção contra "mudo do sistema" ----------------
// O Chrome segue o microfone PADRÃO do sistema; se o sistema trocar o padrão (ex.: plugou um fone)
// ou silenciar o aparelho, a página passaria a mandar silêncio. Por isso: usamos o microfone escolhido
// no seletor (salvo no navegador), avisamos na tela e tentamos reabrir sozinhos.
function obterMicrofone(deviceId) {
  const audio = { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 };
  if (deviceId) audio.deviceId = { exact: deviceId };
  return navigator.mediaDevices.getUserMedia({ audio }).catch((e) => {
    if (deviceId) return navigator.mediaDevices.getUserMedia({ audio: { ...audio, deviceId: undefined } });
    throw e;
  });
}

function trocarFonte(stream) {
  try { est.fonteMic && est.fonteMic.disconnect(); } catch { /* ignora */ }
  if (est.stream && est.stream !== stream) est.stream.getTracks().forEach((t) => t.stop());
  est.stream = stream;
  est.fonteMic = est.ctxCap.createMediaStreamSource(stream);
  est.fonteMic.connect(est.noCap);
  est.fonteMic.connect(est.analisadorMic);
  vigiarMicrofone(stream.getAudioTracks()[0]);
  listarMicrofones();
}

async function reabrirMicrofone(deviceId) {
  try {
    trocarFonte(await obterMicrofone(deviceId));
    return true;
  } catch {
    erro("Não foi possível abrir o microfone. Escolha outro no seletor (mova o mouse para ver os controles).");
    return false;
  }
}

let erroMicrofone = false;
function vigiarMicrofone(faixa) {
  if (!faixa) return;
  faixa.onmute = () => setTimeout(async () => {
    if (!faixa.muted || faixa !== est.stream.getAudioTracks()[0]) return;
    erroMicrofone = true;
    erro(`O sistema silenciou o microfone "${faixa.label}". Tentando reabrir...`);
    await reabrirMicrofone(localStorage.getItem("ane.mic"));
    setTimeout(() => {
      const nova = est.stream.getAudioTracks()[0];
      if (nova.muted) erro("O microfone continua mudo pelo sistema. Escolha outro no seletor (mova o mouse) ou ative-o nas configurações de som.");
    }, 1500);
  }, 1500);
  faixa.onunmute = () => { if (erroMicrofone) { erroMicrofone = false; erro(null); } };
  faixa.onended = () => reabrirMicrofone(localStorage.getItem("ane.mic"));
}

async function listarMicrofones() {
  const sel = $("sel-mic");
  if (!sel || !navigator.mediaDevices.enumerateDevices) return;
  const aparelhos = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput");
  const atual = est.stream ? est.stream.getAudioTracks()[0].getSettings().deviceId : "";
  sel.innerHTML = "";
  for (const d of aparelhos) {
    const op = document.createElement("option");
    op.value = d.deviceId;
    op.textContent = d.label || "Microfone";
    op.selected = d.deviceId === atual;
    sel.appendChild(op);
  }
}

async function escolherMicrofone(deviceId) {
  localStorage.setItem("ane.mic", deviceId);
  if (window.aneAnam) window.aneAnam.trocarMicrofone(deviceId);
  if (await reabrirMicrofone(deviceId)) {
    erroMicrofone = false;
    erro(null);
    aviso("Microfone: " + est.stream.getAudioTracks()[0].label);
  }
}

function aoCapturar(pcm, rms) {
  const agora = performance.now();
  est.nivelMic = rms;
  est.micMax = Math.max(est.micMax, rms);
  if (!est.pronta || est.mudo) return;
  if (est.conversaAnam) {
    // o Anam tem o microfone dele; aqui só medimos (estado "ouvindo" e reconexão do avatar)
    if (rms > LIMIAR_VOZ && !est.tocando && (est.modo !== "ptt" || est.pttAtivo)) est.ultimaVoz = agora;
    return;
  }

  let enviar = true;
  if (est.modo === "ptt") {
    enviar = est.pttAtivo;
  } else if (est.ecoPortao > 0 && (est.tocando || agora - est.fimFalaAne < CAUDA_ECO_MS)) {
    // Portão anti-eco: enquanto ela fala, só passa voz bem mais alta que o eco dela.
    if (rms >= est.ecoPortao) est.portaoAbertoAte = agora + est.ecoSegurarMs;
    if (agora > est.portaoAbertoAte) {
      new Int16Array(pcm).fill(0);   // manda silêncio (mantém o fluxo contínuo)
    }
  }
  if (!enviar) return;

  const passou = est.modo === "ptt" || !(est.tocando && agora > est.portaoAbertoAte);
  if (passou && rms > LIMIAR_VOZ) est.ultimaVoz = agora;
  est.ws.send(pcm);
}

function receberAudio(buf) {
  if (!est.noRep) return;
  // Entrada digital: dispara quando chega a 1ª resposta da Ane (e não na 1ª pausa do Flávio,
  // que pode cair no meio da deixa). A materialização cobre o tempo do avatar começar a falar.
  if (window.aneEntrada) window.aneEntrada.disparar();
  // Avatar ao vivo: a voz vai para a Simli, que devolve vídeo + áudio sincronizados
  // (a latência e o estado "falando" são medidos em simli.js, quando o som sai).
  if (window.aneSimli && window.aneSimli.ativo() && window.aneSimli.enviarVoz(new Int16Array(buf))) return;
  if (window.aneAnam && window.aneAnam.ativo() && window.aneAnam.enviarVoz(buf)) return;
  const agora = performance.now();
  if (est.aguardandoAudio) {
    est.aguardandoAudio = false;
    if (est.ultimaVoz) {
      const ms = Math.round(agora - est.ultimaVoz);
      $("latencia").textContent = `${ms} ms`;
      enviarJSON({ tipo: "latencia", ms });
    }
  }
  const i16 = new Int16Array(buf);
  const f32 = new Float32Array(i16.length);
  for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;
  est.noRep.port.postMessage({ tipo: "audio", dados: f32 }, [f32.buffer]);
}

function limparReproducao() {
  if (est.noRep) est.noRep.port.postMessage({ tipo: "limpar" });
  if (window.aneSimli) window.aneSimli.interromper();
  if (window.aneAnam) window.aneAnam.interromper();
  est.interrompidaEm = performance.now();   // interrupção: sai de "falando" na hora
}

// ---------------- controles ----------------
function alternarMudo() {
  est.mudo = !est.mudo;
  if (est.mudo && est.modo === "auto") enviarJSON({ tipo: "fim_audio" });
  if (window.aneAnam) window.aneAnam.mudo(est.mudo);
  $("btn-mudo").classList.toggle("ativo", est.mudo);
  $("btn-mudo").querySelector("span").textContent = est.mudo ? "Microfone desligado" : "Microfone";
  aviso(est.mudo ? "Microfone desligado" : "Microfone ligado");
}

function alternarModo() {
  est.modo = est.modo === "auto" ? "ptt" : "auto";
  est.pttAtivo = false;
  enviarJSON({ tipo: "modo", valor: est.modo });
  if (est.modo === "ptt") enviarJSON({ tipo: "fim_audio" }); // fecha qualquer fala em andamento
  if (window.aneAnam) window.aneAnam.modoPtt(est.modo === "ptt");
  $("btn-modo").classList.toggle("ativo", est.modo === "ptt");
  $("btn-modo").querySelector("span").textContent = est.modo === "auto" ? "Fala automática" : "Segure ESPAÇO";
  document.body.classList.toggle("modo-ptt", est.modo === "ptt");
  aviso(est.modo === "auto" ? "Modo: fala automática" : "Modo: segure ESPAÇO para falar");
}

function reiniciar() {
  limparReproducao();
  est.aguardandoAudio = true;
  limparLegenda();
  enviarJSON({ tipo: "reiniciar" });
  if (window.aneAnam) window.aneAnam.tentarDeNovo();
  aviso("Conversa reiniciada");
}

function alternarLegenda() {
  est.legenda = !est.legenda;
  localStorage.setItem("ane.legenda", est.legenda ? "1" : "0");
  document.body.classList.toggle("sem-legenda", !est.legenda);
  $("btn-legenda").classList.toggle("ativo", est.legenda);
  aviso(est.legenda ? "Legenda ligada" : "Legenda desligada");
}

function alternarTelaCheia() {
  if (document.fullscreenElement) document.exitFullscreen();
  else document.documentElement.requestFullscreen().catch(() => {});
}

function pttInicio() {
  if (est.modo !== "ptt" || est.pttAtivo || est.mudo) return;
  est.pttAtivo = true;
  limparReproducao();                 // interrompe na hora (o Gemini também detecta e para)
  if (est.conversaAnam && window.aneAnam) window.aneAnam.pttFalar(true);
  if (window.aneAvatar && window.aneAvatar.ativo()) enviarJSON({ tipo: "interromper" });
}

function pttFim() {
  if (!est.pttAtivo) return;
  est.pttAtivo = false;
  est.ultimaVoz = performance.now();
  est.aguardandoAudio = true;
  est.pensandoDesde = est.ultimaVoz;
  if (est.conversaAnam && window.aneAnam) window.aneAnam.pttFalar(false);
  else enviarJSON({ tipo: "ptt_fim" });
}

function comecar() {
  if (est.iniciado) return;
  document.body.classList.add("iniciado");
  document.documentElement.requestFullscreen().catch(() => {});
  iniciar();
}

document.addEventListener("keydown", (e) => {
  if (e.code === "Space") {
    e.preventDefault();
    if (!e.repeat) pttInicio();
    return;
  }
  if (e.repeat) return;
  if (!est.iniciado) {
    if (e.code === "Enter") comecar();
    return;
  }
  if (e.code === "KeyM") alternarMudo();
  else if (e.code === "KeyP") alternarModo();
  else if (e.code === "KeyR") reiniciar();
  else if (e.code === "KeyL") alternarLegenda();
  else if (e.code === "KeyF") alternarTelaCheia();
  else if (e.code === "KeyD") $("depuracao").hidden = !$("depuracao").hidden;
});
document.addEventListener("keyup", (e) => {
  if (e.code === "Space") { e.preventDefault(); pttFim(); }
});

// Controles somem quando o mouse fica parado.
let mouseTimer = null;
document.addEventListener("mousemove", () => {
  document.body.classList.add("mouse");
  clearTimeout(mouseTimer);
  mouseTimer = setTimeout(() => document.body.classList.remove("mouse"), 2500);
});

// ---------------- estado visual ----------------
const SEGURA_FALANDO_MS = 400;   // pausas curtas no áudio não tiram do estado "falando"

function calcularVisual(agora) {
  if (est.tocando || (est.fimFalaAne && agora - est.fimFalaAne < SEGURA_FALANDO_MS && !est.interrompidaEm)) return "falando";
  if (est.modo === "ptt" ? est.pttAtivo : (est.vozServidor || agora - est.ultimaVoz < 350)) return "ouvindo";
  if (est.pensandoDesde && agora - est.pensandoDesde < PENSANDO_MAX_MS && est.aguardandoAudio) return "pensando";
  return "ociosa";
}

const NOMES_ESTADO = { ociosa: "Pronta para conversar", ouvindo: "Ouvindo", pensando: "Pensando", falando: "Falando" };

function quadro() {
  const agora = performance.now();
  const v = calcularVisual(agora);
  if (v !== est.visual) {
    if (v === "falando") est.trocasFalando = (est.trocasFalando || 0) + 1;
    est.visual = v;
    document.body.dataset.estado = v;
    $("estado-texto").textContent = est.modo === "ptt" && v === "ociosa" ? "Segure ESPAÇO para falar" : NOMES_ESTADO[v];
  }
  if (!$("depuracao").hidden) {
    $("nivel-mic").textContent = est.nivelMic.toFixed(3);
    $("nivel-ane").textContent = est.nivelAne.toFixed(3);
    $("portao").textContent = est.ecoPortao;
    const iv = window.infoVideo ? window.infoVideo() : null;
    $("info-video").textContent = iv ? `${iv.video} ${iv.tempo}s ${iv.tocando ? "▶" : "⏸"} perdidos ${iv.perdidos}` : "foto";
  }
  requestAnimationFrame(quadro);
}

// ---------------- textos na tela ----------------
function indicador(tipo, texto) {
  const el = $("conexao");
  el.dataset.tipo = tipo;
  el.title = texto;
  $("conexao-texto").textContent = texto;
}

function erro(msg) {
  const el = $("erro");
  el.classList.toggle("visivel", !!msg);
  if (msg) el.textContent = msg;
}

let avisoTimer = null;
function aviso(texto) {
  const el = $("aviso");
  el.textContent = texto;
  el.classList.add("visivel");
  clearTimeout(avisoTimer);
  avisoTimer = setTimeout(() => el.classList.remove("visivel"), 1600);
}

function adicionarFala(quem, texto) {
  clearTimeout(est.legendaTimer);
  if (quem === "voce") {
    if (est.textoAne && !est.tocando) est.textoAne = "";   // nova pergunta: limpa a resposta anterior
    est.textoVoce += texto;
  } else {
    est.textoAne += texto;
  }
  $("legenda-voce").textContent = est.textoVoce.trim();
  $("legenda-ane").textContent = est.textoAne.trim();
  $("legenda").classList.add("visivel");
  $("legenda-ane").scrollTop = $("legenda-ane").scrollHeight;
}

function fimDeTurno() {
  est.textoVoce = "";
  est.legendaTimer = setTimeout(limparLegenda, LEGENDA_SOME_MS);
}

function limparLegenda() {
  est.textoVoce = est.textoAne = "";
  $("legenda").classList.remove("visivel");
}

$("inicio").addEventListener("click", comecar);
$("btn-mudo").addEventListener("click", alternarMudo);
$("btn-modo").addEventListener("click", alternarModo);
$("btn-reiniciar").addEventListener("click", reiniciar);
$("btn-legenda").addEventListener("click", alternarLegenda);
$("btn-tela").addEventListener("click", alternarTelaCheia);
$("sel-mic").addEventListener("change", (e) => escolherMicrofone(e.target.value));
if (navigator.mediaDevices) navigator.mediaDevices.addEventListener("devicechange", () => { if (est.iniciado) listarMicrofones(); });
// Botões não devem "clicar" com espaço (espaço é o botão de falar).
document.querySelectorAll("button").forEach((b) => b.addEventListener("keyup", (e) => e.preventDefault()));
document.body.classList.toggle("sem-legenda", !est.legenda);
$("btn-legenda").classList.toggle("ativo", est.legenda);
conectarServidor();
