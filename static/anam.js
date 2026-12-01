// Ane ao vivo — avatar com boca sincronizada pelo Anam (modo "audio passthrough").
// A voz do Gemini (PCM 16 bits, 24 kHz — o formato nativo do Anam) é repassada à avatar,
// que devolve vídeo + som sincronizados. O token vem do servidor (a chave nunca vem para cá).
// Se a sessão cair (no plano grátis, a cada 3 min), volta para os vídeos locais e reconecta
// quando alguém falar de novo.
import { createClient, AnamEvent } from "/static/vendor/anam-sdk.esm.js";

const LIMIAR_SOM = 0.008;
const SEGURA_SOM_MS = 250;
const TEMPO_CONEXAO_MS = 20000;

const an = {
  cliente: null, entrada: null, ativo: false, conectando: false, semUso: false,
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
  est.anamAtivo = false;
  document.body.classList.remove("modo-ao-vivo");
  if (est.analisadorAneLocal) est.analisadorAne = est.analisadorAneLocal;
  est.tocando = false;
  const cliente = an.cliente;
  an.cliente = null; an.entrada = null;
  if (cliente) cliente.stopStreaming().catch(() => {});
  if (estava) aviso("Avatar ao vivo reconectando — usando vídeo local");
  enviarJSON({ tipo: "diag", anam: "desligado", motivo: String(motivo || "") });
}

async function conectar() {
  if (an.conectando || an.ativo || an.semUso) return;
  an.conectando = true;
  try {
    const r = await (await fetch("/api/anam/sessao", { cache: "no-store" })).json();
    if (!r.ativo) {
      if (/não está em uso/.test(r.motivo || "")) an.semUso = true;
      else enviarJSON({ tipo: "diag", anam: "falhou", motivo: r.motivo });
      return;
    }
    montarElementos();
    const cliente = createClient(r.session_token, { disableInputAudio: true });   // o microfone é nosso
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

    const t0 = performance.now();
    await cliente.streamToVideoElement("anam-video");
    an.entrada = cliente.createAgentAudioInputStream({ encoding: "pcm_s16le", sampleRate: 24000, channels: 1 });
    await pronto;
    an.ativo = true;
    est.anamAtivo = true;
    document.body.classList.add("modo-ao-vivo");
    enviarJSON({ tipo: "diag", anam: "conectado", ms: Math.round(performance.now() - t0),
                 w: an.video.videoWidth, h: an.video.videoHeight });
  } catch (e) {
    desativar(e && e.message);
  } finally {
    an.conectando = false;
  }
}

// Som da avatar: se o SDK não tocar pelo <video>, toca por um <audio>; e mede o volume
// (anéis, estado "falando", portão anti-eco).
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
  if (an.ativo && an.analisador) {
    an.analisador.getFloatTimeDomainData(an.bufTempo);
    let q = 0;
    for (let i = 0; i < an.bufTempo.length; i++) q += an.bufTempo[i] * an.bufTempo[i];
    const rms = Math.sqrt(q / an.bufTempo.length);
    est.nivelAne = rms;
    const agora = performance.now();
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
  requestAnimationFrame(medir);
}
requestAnimationFrame(medir);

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
}

window.aneAnam = { conectar, enviarVoz, fimFala, interromper, ativo: () => an.ativo };
