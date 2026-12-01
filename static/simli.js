// Ane ao vivo — avatar com boca sincronizada (Simli).
// A voz do Gemini (PCM 24 kHz) é convertida para 16 kHz e enviada à Simli, que devolve por WebRTC
// o vídeo da avatar falando + o mesmo áudio, já sincronizados. Se a Simli falhar ou cair,
// a página volta sozinha para os vídeos locais (app.js/avatar.js continuam funcionando).
import { SimliClient, LogLevel } from "/static/vendor/simli-client.esm.js";

const LIMIAR_SOM = 0.008;        // RMS acima disso = ela está falando (áudio que sai da Simli)
const SEGURA_SOM_MS = 250;       // pausas menores que isso não contam como "parou de falar"
const TEMPO_CONEXAO_MS = 15000;

// Conversão de taxa com filtro (sinc janelado), em fluxo contínuo: 24 kHz -> 16 kHz sem distorção.
class Reamostrador {
  constructor(de, para, meia = 16) {
    this.passo = de / para;
    this.corte = Math.min(1, para / de) * 0.92;
    this.N = meia;
    this.reset();
  }
  reset() { this.hist = new Float32Array(0); this.pos = 0; }
  processar(entrada) {
    const buf = new Float32Array(this.hist.length + entrada.length);
    buf.set(this.hist); buf.set(entrada, this.hist.length);
    const { N, corte } = this;
    const saida = [];
    while (this.pos + N < buf.length) {
      const c = Math.floor(this.pos), frac = this.pos - c;
      let soma = 0, pesos = 0;
      for (let k = -N + 1; k <= N; k++) {
        const i = c + k;
        if (i < 0) continue;
        const x = k - frac;
        const janela = 0.5 + 0.5 * Math.cos(Math.PI * x / N);
        const sinc = x === 0 ? corte : Math.sin(Math.PI * corte * x) / (Math.PI * x);
        const g = sinc * janela;
        soma += buf[i] * g; pesos += g;
      }
      saida.push(pesos ? soma / pesos : 0);
      this.pos += this.passo;
    }
    const descarte = Math.max(0, Math.floor(this.pos) - N);
    this.hist = buf.slice(descarte);
    this.pos -= descarte;
    return saida;
  }
}

const sim = {
  cliente: null, ativo: false, conectando: false,
  video: null, audio: null, quadro: null,
  reamostrador: new Reamostrador(24000, 16000),
  analisador: null, bufTempo: new Float32Array(1024),
  ultimoSom: 0, primeiroChunkEm: 0,
};

function montarElementos() {
  if (sim.quadro) return;
  sim.quadro = document.createElement("div");
  sim.quadro.className = "quadro-vivo";
  sim.video = document.createElement("video");
  sim.video.autoplay = true; sim.video.playsInline = true; sim.video.muted = true;
  sim.audio = document.createElement("audio");
  sim.audio.autoplay = true;
  sim.quadro.append(sim.video, sim.audio);
  sim.quadro.classList.add("em-uso");
  document.getElementById("palco").appendChild(sim.quadro);
}

function desativar(motivo) {
  const estava = sim.ativo;
  sim.ativo = false;
  est.simliAtivo = false;
  document.body.classList.remove("modo-ao-vivo");
  if (est.analisadorAneLocal) est.analisadorAne = est.analisadorAneLocal;
  if (estava) {
    est.tocando = false;
    aviso("Avatar ao vivo indisponível — usando vídeo local");
    enviarJSON({ tipo: "diag", simli: "desligado", motivo: String(motivo || "") });
  }
}

async function conectar() {
  if (sim.conectando || sim.ativo || sim.semChave) return;
  sim.conectando = true;
  try {
    const r = await (await fetch("/api/simli/sessao", { cache: "no-store" })).json();
    if (!r.ativo) {
      if (/não definida/.test(r.motivo || "")) sim.semChave = true;   // sem chave: nem tenta de novo
      enviarJSON({ tipo: "diag", simli: "não usado", motivo: r.motivo });
      return;
    }
    montarElementos();
    const cliente = new SimliClient(r.session_token, sim.video, sim.audio, r.ice_servers, LogLevel.ERROR, "livekit");
    sim.cliente = cliente;

    const iniciou = new Promise((ok, falha) => {
      cliente.on("start", ok);
      cliente.on("startup_error", (m) => falha(new Error(m)));
      setTimeout(() => falha(new Error("tempo esgotado ao conectar")), TEMPO_CONEXAO_MS);
    });
    cliente.on("error", (d) => enviarJSON({ tipo: "diag", simli: "erro", detalhe: String(d) }));
    // Sessão encerrada (ex.: 10 min sem falar). NÃO reconecta sozinha, para não gastar minutos com a
    // página parada: volta quando alguém falar de novo (app.js chama conectar() ao detectar fala).
    cliente.on("stop", () => desativar("sessão encerrada"));

    const t0 = performance.now();
    await cliente.start();
    await iniciou;
    ligarMedidor();
    sim.ativo = true;
    est.simliAtivo = true;
    document.body.classList.add("modo-ao-vivo");
    enviarJSON({ tipo: "diag", simli: "conectado", ms: Math.round(performance.now() - t0) });
  } catch (e) {
    desativar(e && e.message);
    enviarJSON({ tipo: "diag", simli: "falhou", motivo: String(e && e.message || e) });
    try { sim.cliente && sim.cliente.stop(); } catch { /* ignora */ }
  } finally {
    sim.conectando = false;
  }
}

// Mede o volume do áudio que SAI da Simli (já sincronizado com o vídeo): anéis, estados e portão anti-eco.
function ligarMedidor(tentativa = 0) {
  const fluxo = sim.audio.srcObject;
  if (!fluxo || !fluxo.getAudioTracks().length || !est.ctxRep) {
    // a faixa de áudio da Simli pode chegar um instante depois do "start"
    if (tentativa < 50) setTimeout(() => ligarMedidor(tentativa + 1), 200);
    else enviarJSON({ tipo: "diag", simli: "sem faixa de áudio para medir" });
    return;
  }
  const fonte = est.ctxRep.createMediaStreamSource(fluxo);
  sim.analisador = est.ctxRep.createAnalyser();
  sim.analisador.fftSize = 1024;
  sim.analisador.smoothingTimeConstant = 0.55;
  fonte.connect(sim.analisador);            // só mede; o som toca pelo <audio> da Simli
  est.analisadorAne = sim.analisador;
  requestAnimationFrame(medir);
}

function medir() {
  if (sim.ativo && sim.analisador) {
    sim.analisador.getFloatTimeDomainData(sim.bufTempo);
    let q = 0;
    for (let i = 0; i < sim.bufTempo.length; i++) q += sim.bufTempo[i] * sim.bufTempo[i];
    const rms = Math.sqrt(q / sim.bufTempo.length);
    est.nivelAne = rms;
    const agora = performance.now();
    if (rms > LIMIAR_SOM) {
      if (!est.tocando) {
        est.tocando = true;
        est.interrompidaEm = 0;
        if (est.aguardandoAudio) {        // primeira fala desta resposta: mede a latência total
          est.aguardandoAudio = false;
          const total = est.ultimaVoz ? Math.round(agora - est.ultimaVoz) : null;
          const simli = sim.primeiroChunkEm ? Math.round(agora - sim.primeiroChunkEm) : null;
          if (total) document.getElementById("latencia").textContent = `${total} ms (Simli ${simli} ms)`;
          enviarJSON({ tipo: "latencia", ms: total, simli_ms: simli });
          sim.primeiroChunkEm = 0;
        }
      }
      sim.ultimoSom = agora;
    } else if (est.tocando && agora - sim.ultimoSom > SEGURA_SOM_MS) {
      est.tocando = false;
      est.fimFalaAne = agora;
    }
  }
  requestAnimationFrame(medir);
}

// Chamado pelo app.js para cada pedaço de voz do Gemini (Int16, 24 kHz).
function enviarVoz(i16) {
  if (!sim.ativo) return false;
  if (!sim.primeiroChunkEm && est.aguardandoAudio) sim.primeiroChunkEm = performance.now();
  const f = new Float32Array(i16.length);
  for (let i = 0; i < i16.length; i++) f[i] = i16[i] / 32768;
  const saida = sim.reamostrador.processar(f);
  const pcm = new Int16Array(saida.length);
  for (let i = 0; i < saida.length; i++) {
    const s = Math.max(-1, Math.min(1, saida[i]));
    pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  sim.cliente.sendAudioData(new Uint8Array(pcm.buffer));
  return true;
}

// Interrupção: ela para de falar na hora.
function interromper() {
  if (!sim.ativo) return;
  try { sim.cliente.ClearBuffer(); } catch { /* ignora */ }
  sim.reamostrador.reset();
  sim.primeiroChunkEm = 0;
}

window.aneSimli = { conectar, enviarVoz, interromper, ativo: () => sim.ativo };
