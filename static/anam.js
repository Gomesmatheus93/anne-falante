// Ane ao vivo — avatar Anam. O token vem do servidor (a chave nunca vem para cá).
//
// Dois modos (o servidor decide e avisa no token):
// - "conversa" (Anam completo): o Anam ouve o microfone, transcreve em português, fala com voz
//   própria e mexe a boca. Quando o Flávio termina de falar, o texto vai para o servidor, o Claude
//   escreve a resposta e os pedaços voltam para cá; o Anam já vai falando enquanto o resto chega.
// - "passthrough": a voz do Gemini (PCM 16 bits, 24 kHz) é repassada à avatar, que devolve vídeo + som.
//
// Se a sessão cair (limite de tempo do plano), reconecta sozinha; a conversa continua, porque a
// memória fica no servidor.
import { createClient, AnamEvent } from "/static/vendor/anam-sdk.esm.js";

const LIMIAR_SOM = 0.008;
const SEGURA_SOM_MS = 250;
const TEMPO_CONEXAO_MS = 20000;
const RECONECTAR_SE_VOZ_MS = 120000;   // caiu e alguém falou nos últimos 2 min: reconecta na hora

const an = {
  cliente: null, entrada: null, ativo: false, conectando: false, semUso: false,
  conversa: false, fala: null, ultimaFalaUsuario: "", desligadoEm: 0, falhas: 0,
  mudo: false, ptt: false,
  quadro: null, video: null, audio: null, emFala: false,
  analisador: null, bufTempo: new Float32Array(1024), ultimoSom: 0,
};

function montarElementos() {
  if (an.quadro) return;
  an.quadro = document.createElement("div");
  an.quadro.className = "quadro-vivo em-uso";
  an.video = document.createElement("video");
  an.video.id = "anam-video";
  an.video.autoplay = true; an.video.playsInline = true;
  an.audio = document.createElement("audio");
  an.audio.autoplay = true;
  an.quadro.append(an.video, an.audio);
  document.getElementById("palco").appendChild(an.quadro);
}

function desativar(motivo) {
  const estava = an.ativo;
  an.ativo = false;
  an.emFala = false;
  an.fala = null;
  an.desligadoEm = performance.now();
  est.anamAtivo = false;
  est.vozServidor = false;
  document.body.classList.remove("modo-ao-vivo");
  if (est.analisadorAneLocal) est.analisadorAne = est.analisadorAneLocal;
  est.tocando = false;
  const cliente = an.cliente;
  an.cliente = null; an.entrada = null;
  if (cliente) cliente.stopStreaming().catch(() => {});
  if (estava) aviso(an.conversa ? "Avatar reconectando..." : "Avatar ao vivo reconectando — usando vídeo local");
  enviarJSON({ tipo: "diag", anam: "desligado", motivo: String(motivo || "") });
}

async function conectar() {
  if (an.conectando || an.ativo || an.semUso) return;
  an.conectando = true;
  try {
    const r = await (await fetch("/api/anam/sessao", { cache: "no-store" })).json();
    if (!r.ativo) {
      if (/não está em uso/.test(r.motivo || "")) an.semUso = true;
      else {
        an.falhas++;
        enviarJSON({ tipo: "diag", anam: "falhou", motivo: r.motivo });
        if (an.conversa) erro("Não foi possível abrir o avatar: " + (r.motivo || "erro desconhecido"));
      }
      return;
    }
    an.conversa = !!r.conversa;
    montarElementos();
    const mic = localStorage.getItem("ane.mic");
    const cliente = an.conversa
      ? createClient(r.session_token, mic ? { audioDeviceId: mic } : {})   // o Anam ouve o microfone
      : createClient(r.session_token, { disableInputAudio: true });        // o microfone é do Gemini
    an.cliente = cliente;

    const pronto = new Promise((ok, falha) => {
      cliente.addListener(AnamEvent.VIDEO_PLAY_STARTED, ok);
      setTimeout(() => falha(new Error("tempo esgotado ao conectar")), TEMPO_CONEXAO_MS);
    });
    pronto.catch(() => {});   // se a conexão falhar antes, o erro já é tratado abaixo (sem aviso solto no console)
    cliente.addListener(AnamEvent.AUDIO_STREAM_STARTED, (fluxo) => ligarSom(fluxo));
    cliente.addListener(AnamEvent.CONNECTION_CLOSED, (motivo, detalhe) => {
      if (an.cliente === cliente) desativar(`${motivo} ${detalhe || ""}`);
    });
    if (an.conversa) ouvirConversa(cliente);

    const t0 = performance.now();
    await cliente.streamToVideoElement("anam-video");
    if (!an.conversa) {
      an.entrada = cliente.createAgentAudioInputStream({ encoding: "pcm_s16le", sampleRate: 24000, channels: 1 });
    }
    await pronto;
    an.ativo = true;
    an.falhas = 0;
    est.anamAtivo = true;
    document.body.classList.add("modo-ao-vivo");
    if (an.conversa) { erro(null); aplicarMicrofone(); }
    enviarJSON({ tipo: "diag", anam: "conectado", conversa: an.conversa, ms: Math.round(performance.now() - t0),
                 w: an.video.videoWidth, h: an.video.videoHeight });
  } catch (e) {
    an.falhas++;
    desativar(e && e.message);
  } finally {
    an.conectando = false;
  }
}

// ---------------- modo conversa: o Anam ouve, o Claude pensa ----------------
function ouvirConversa(cliente) {
  cliente.addListener(AnamEvent.USER_SPEECH_STARTED, () => {
    est.vozServidor = true;
    est.ultimaVoz = performance.now();
  });
  cliente.addListener(AnamEvent.USER_SPEECH_ENDED, () => {
    est.vozServidor = false;
    est.ultimaVoz = performance.now();
    est.pensandoDesde = est.ultimaVoz;
    est.aguardandoAudio = true;
  });
  // Fim de uma fala do Flávio: a última mensagem da história é dele => manda para o Claude.
  cliente.addListener(AnamEvent.MESSAGE_HISTORY_UPDATED, (mensagens) => {
    const ultima = mensagens && mensagens[mensagens.length - 1];
    if (!ultima || ultima.role !== "user") return;
    const texto = (ultima.content || "").trim();
    const chave = `${ultima.id}|${texto}`;
    if (!texto || chave === an.ultimaFalaUsuario) return;
    an.ultimaFalaUsuario = chave;
    encerrarFala();                       // se ela ainda estava falando, a fala nova manda
    est.pensandoDesde = performance.now();
    est.aguardandoAudio = true;
    adicionarFala("voce", texto);
    enviarJSON({ tipo: "fala", id: String(ultima.id || Date.now()), texto });
  });
  // Ele falou por cima dela: o Anam já parou a voz; o Claude para de escrever.
  cliente.addListener(AnamEvent.TALK_STREAM_INTERRUPTED, () => {
    an.fala = null;
    est.interrompidaEm = performance.now();
    enviarJSON({ tipo: "cancelar" });
  });
}

// Pedaço da resposta do Claude: o Anam fala na hora (uma "fala" por resposta).
function falarPedaco(id, texto) {
  if (!an.ativo || !an.cliente || !texto) return;
  try {
    if (!an.fala || an.fala.id !== id) {
      if (an.fala && an.fala.id !== id) encerrarFala();
      an.fala = { id, fluxo: an.cliente.createTalkMessageStream() };
    }
    if (an.fala.fluxo.isActive()) an.fala.fluxo.streamMessageChunk(texto, false);
  } catch (e) {
    enviarJSON({ tipo: "diag", anam: "falha ao falar", erro: String(e && e.message) });
  }
}

function fimResposta(id) {
  if (an.fala && an.fala.id === id) encerrarFala();
}

function encerrarFala() {
  const fala = an.fala;
  an.fala = null;
  if (fala && fala.fluxo.isActive()) {
    try { fala.fluxo.endMessage(); } catch { /* já encerrada */ }
  }
}

// Microfone do Anam: desligado (M), ou só com ESPAÇO apertado (modo P).
function aplicarMicrofone(falando = false) {
  if (!an.conversa || !an.ativo || !an.cliente) return;
  const fechar = an.mudo || (an.ptt && !falando);
  try {
    if (fechar) an.cliente.muteInputAudio(); else an.cliente.unmuteInputAudio();
  } catch { /* sessão fechando */ }
}

function mudo(valor) { an.mudo = valor; aplicarMicrofone(); }
function modoPtt(valor) { an.ptt = valor; aplicarMicrofone(); }
function pttFalar(apertado) {
  if (apertado) { interromper(); aplicarMicrofone(true); }
  else setTimeout(() => { if (!est.pttAtivo) aplicarMicrofone(false); }, 600);  // deixa terminar a última palavra
}

async function trocarMicrofone(deviceId) {
  if (!an.conversa || !an.ativo || !an.cliente || !deviceId) return;
  try { await an.cliente.changeAudioInputDevice(deviceId); } catch (e) {
    enviarJSON({ tipo: "diag", anam: "falha ao trocar microfone", erro: String(e && e.message) });
  }
}

// ---------------- som e estado ----------------
// Som da avatar: se o SDK não tocar pelo <video>, toca por um <audio>; e mede o volume
// (anéis, estado "falando").
function ligarSom(fluxo) {
  if (!fluxo) return;
  const videoTemSom = an.video.srcObject && an.video.srcObject.getAudioTracks
    && an.video.srcObject.getAudioTracks().length > 0;
  if (!videoTemSom) an.audio.srcObject = fluxo;
  if (!est.ctxRep) return;
  const fonte = est.ctxRep.createMediaStreamSource(fluxo);
  an.analisador = est.ctxRep.createAnalyser();
  an.analisador.fftSize = 1024;
  an.analisador.smoothingTimeConstant = 0.55;
  fonte.connect(an.analisador);
  est.analisadorAne = an.analisador;
  enviarJSON({ tipo: "diag", anam: "som", pelo_video: !!videoTemSom });
}

function medir() {
  const agora = performance.now();
  if (an.ativo && an.analisador) {
    an.analisador.getFloatTimeDomainData(an.bufTempo);
    let q = 0;
    for (let i = 0; i < an.bufTempo.length; i++) q += an.bufTempo[i] * an.bufTempo[i];
    const rms = Math.sqrt(q / an.bufTempo.length);
    est.nivelAne = rms;
    if (rms > LIMIAR_SOM) {
      if (!est.tocando) {
        est.tocando = true;
        est.interrompidaEm = 0;
        if (est.aguardandoAudio) {
          est.aguardandoAudio = false;
          const total = est.ultimaVoz ? Math.round(agora - est.ultimaVoz) : null;
          if (total) document.getElementById("latencia").textContent = `${total} ms (Anam)`;
          enviarJSON({ tipo: "latencia", ms: total, provedor: "anam" });
        }
      }
      an.ultimoSom = agora;
    } else if (est.tocando && agora - an.ultimoSom > SEGURA_SOM_MS) {
      est.tocando = false;
      est.fimFalaAne = agora;
    }
  }
  // Modo conversa: sem o Anam ninguém ouve. Caiu (fim do tempo da sessão)? Reconecta se a sala
  // está ativa; se ficou 2 min em silêncio, espera alguém falar (economiza minutos do plano).
  if (an.conversa && est.iniciado && !an.ativo && !an.conectando && !an.semUso) {
    const espera = Math.min(15000, 1000 * 2 ** an.falhas);
    if (agora - an.desligadoEm > espera && agora - est.ultimaVoz < RECONECTAR_SE_VOZ_MS) conectar();
  }
  requestAnimationFrame(medir);
}
requestAnimationFrame(medir);

// ---------------- modo passthrough (voz do Gemini) ----------------
// Pedaço de voz do Gemini (PCM 16 bits, 24 kHz). Devolve false se o avatar não está ativo.
function enviarVoz(buf) {
  if (!an.ativo || !an.entrada) return false;
  try {
    an.entrada.sendAudioChunk(new Uint8Array(buf));
    an.emFala = true;
    return true;
  } catch (e) {
    desativar("falha ao enviar áudio: " + (e && e.message));
    return false;
  }
}

// Fim da resposta do Gemini: fecha a fala.
function fimFala() {
  if (!an.ativo || !an.entrada || !an.emFala) return;
  try { an.entrada.endSequence(); } catch { /* ignora */ }
  an.emFala = false;
}

// Interrupção: ela para na hora.
function interromper() {
  if (!an.ativo || !an.cliente) return;
  try { an.cliente.interruptPersona(); } catch { /* não estava falando */ }
  try { an.entrada && an.entrada.endSequence(); } catch { /* ignora */ }
  an.emFala = false;
  if (an.conversa && an.fala) { an.fala = null; enviarJSON({ tipo: "cancelar" }); }
}

window.aneAnam = {
  conectar, enviarVoz, fimFala, interromper, ativo: () => an.ativo,
  falarPedaco, fimResposta, mudo, modoPtt, pttFalar, trocarMicrofone,
};
