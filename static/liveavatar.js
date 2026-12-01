// Ane ao vivo — avatar com boca sincronizada pelo HeyGen LiveAvatar (modo LITE).
// O SERVIDOR cria a sessão e manda a voz do Gemini ao LiveAvatar; aqui a página só entra na
// sala LiveKit para mostrar o vídeo e tocar o som (já sincronizados). Se algo falhar ou a sessão
// acabar, a página volta sozinha para os vídeos locais e o servidor volta a mandar o áudio para cá.
import { Room, RoomEvent, Track } from "/static/vendor/livekit-client.esm.js";

const LIMIAR_SOM = 0.008;      // RMS acima disso = ela está falando
const SEGURA_SOM_MS = 250;     // pausas menores que isso não contam como "parou de falar"
const ESPERA_VIDEO_MS = 20000; // tempo máximo para o vídeo aparecer depois da sessão pronta

const av = {
  habilitado: false, ativo: false, iniciando: false,
  sala: null, quadro: null, video: null, audio: null,
  analisador: null, bufTempo: new Float32Array(1024), ultimoSom: 0, esperaVideo: null,
};

function montarElementos() {
  if (av.quadro) return;
  av.quadro = document.createElement("div");
  av.quadro.className = "quadro-vivo em-uso";
  av.video = document.createElement("video");
  av.video.autoplay = true; av.video.playsInline = true; av.video.muted = true;
  av.audio = document.createElement("audio");
  av.audio.autoplay = true;
  av.quadro.append(av.video, av.audio);
  document.getElementById("palco").appendChild(av.quadro);
}

function voltarParaLocal(motivo, avisarServidor = true) {
  const estava = av.ativo;
  av.ativo = false;
  av.iniciando = false;
  clearTimeout(av.esperaVideo);
  document.body.classList.remove("modo-ao-vivo");
  if (est.analisadorAneLocal) est.analisadorAne = est.analisadorAneLocal;
  est.tocando = false;
  if (av.sala) { av.sala.disconnect().catch(() => {}); av.sala = null; }
  if (avisarServidor) enviarJSON({ tipo: "avatar_parar", motivo: "USER_CLOSED" });
  if (estava) aviso("Avatar ao vivo encerrado — usando vídeo local");
  enviarJSON({ tipo: "diag", liveavatar: "local", motivo: String(motivo || "") });
}

// Pede ao servidor para abrir uma sessão (só depois do "Iniciar", para não gastar créditos à toa).
function iniciar() {
  if (!av.habilitado || av.ativo || av.iniciando) return;
  av.iniciando = true;
  enviarJSON({ tipo: "avatar_iniciar" });
}

async function entrarNaSala(url, token) {
  montarElementos();
  const sala = new Room({ adaptiveStream: true, dynacast: true });
  av.sala = sala;
  const anexar = (track) => {
    if (track.kind === Track.Kind.Video) {
      track.attach(av.video);
      av.video.onplaying = () => ativar();
    } else if (track.kind === Track.Kind.Audio) {
      track.attach(av.audio);
      ligarMedidor();
    }
  };
  sala.on(RoomEvent.TrackSubscribed, anexar);
  sala.on(RoomEvent.Disconnected, () => { if (av.sala === sala) voltarParaLocal("sala desconectada"); });
  await sala.connect(url, token);
  // faixas que já estavam publicadas antes de entrarmos
  for (const p of sala.remoteParticipants.values()) {
    for (const pub of p.trackPublications.values()) if (pub.track) anexar(pub.track);
  }
  av.esperaVideo = setTimeout(() => { if (!av.ativo) voltarParaLocal("o vídeo não chegou a tempo"); }, ESPERA_VIDEO_MS);
}

function ativar() {
  if (av.ativo) return;
  clearTimeout(av.esperaVideo);
  av.ativo = true;
  av.iniciando = false;
  document.body.classList.add("modo-ao-vivo");
  enviarJSON({ tipo: "diag", liveavatar: "vídeo na tela", w: av.video.videoWidth, h: av.video.videoHeight });
}

// Mede o som que SAI do avatar (sincronizado com o vídeo): anéis, estados e portão anti-eco.
function ligarMedidor() {
  const fluxo = av.audio.srcObject;
  if (!fluxo || !est.ctxRep) return;
  const fonte = est.ctxRep.createMediaStreamSource(fluxo);
  av.analisador = est.ctxRep.createAnalyser();
  av.analisador.fftSize = 1024;
  av.analisador.smoothingTimeConstant = 0.55;
  fonte.connect(av.analisador);             // só mede; o som toca pelo <audio>
  est.analisadorAne = av.analisador;
}

function medir() {
  if (av.ativo && av.analisador) {
    av.analisador.getFloatTimeDomainData(av.bufTempo);
    let q = 0;
    for (let i = 0; i < av.bufTempo.length; i++) q += av.bufTempo[i] * av.bufTempo[i];
    const rms = Math.sqrt(q / av.bufTempo.length);
    est.nivelAne = rms;
    const agora = performance.now();
    if (rms > LIMIAR_SOM) {
      if (!est.tocando) {
        est.tocando = true;
        est.interrompidaEm = 0;
        if (est.aguardandoAudio) {          // primeira fala da resposta: latência total
          est.aguardandoAudio = false;
          const total = est.ultimaVoz ? Math.round(agora - est.ultimaVoz) : null;
          if (total) document.getElementById("latencia").textContent = `${total} ms (LiveAvatar)`;
          enviarJSON({ tipo: "latencia", ms: total, provedor: "liveavatar" });
        }
      }
      av.ultimoSom = agora;
    } else if (est.tocando && agora - av.ultimoSom > SEGURA_SOM_MS) {
      est.tocando = false;
      est.fimFalaAne = agora;
    }
  }
  requestAnimationFrame(medir);
}
requestAnimationFrame(medir);

// Mensagens do servidor: {"tipo": "avatar", "evento": ...}
async function mensagem(m) {
  if (m.evento === "pronto") {
    try {
      await entrarNaSala(m.livekit_url, m.livekit_token);
    } catch (e) {
      voltarParaLocal("não entrou na sala: " + (e && e.message));
    }
  } else if (m.evento === "falhou") {
    av.iniciando = false;
    enviarJSON({ tipo: "diag", liveavatar: "falhou", detalhe: m.detalhe });
    aviso("Avatar ao vivo indisponível — usando vídeo local");
  } else if (m.evento === "encerrada") {
    voltarParaLocal("sessão encerrada", false);   // o servidor já sabe
  } else if (m.evento === "erro") {
    enviarJSON({ tipo: "diag", liveavatar: "erro", detalhe: m.detalhe });
  }
}

// Descobre se o LiveAvatar está configurado no servidor.
fetch("/api/avatar", { cache: "no-store" }).then((r) => r.json()).then((c) => {
  av.habilitado = c.ao_vivo === "liveavatar";
}).catch(() => {});

window.aneAvatar = {
  iniciar, mensagem,
  ativo: () => av.ativo,
  habilitado: () => av.habilitado,
};
