// Captura do microfone: converte para PCM 16 bits mono 16 kHz em blocos de 512 amostras (~32 ms).
// Normalmente o AudioContext já roda a 16 kHz (razão 1); se o navegador não permitir,
// faz uma reamostragem linear simples a partir da taxa nativa.
const TAXA_ALVO = 16000;
const TAM_BLOCO = 512;

class Captura extends AudioWorkletProcessor {
  constructor() {
    super();
    this.razao = sampleRate / TAXA_ALVO;
    this.pos = 0;
    this.anterior = 0;
    this.bloco = new Int16Array(TAM_BLOCO);
    this.n = 0;
    this.somaQuad = 0;
  }

  empurrar(amostra) {
    const s = Math.max(-1, Math.min(1, amostra));
    this.bloco[this.n++] = s < 0 ? s * 0x8000 : s * 0x7fff;
    this.somaQuad += s * s;
    if (this.n === TAM_BLOCO) {
      const rms = Math.sqrt(this.somaQuad / TAM_BLOCO);
      this.port.postMessage({ pcm: this.bloco.buffer, rms }, [this.bloco.buffer]);
      this.bloco = new Int16Array(TAM_BLOCO);
      this.n = 0;
      this.somaQuad = 0;
    }
  }

  process(entradas) {
    const canal = entradas[0] && entradas[0][0];
    if (!canal) return true;
    if (this.razao === 1) {
      for (let i = 0; i < canal.length; i++) this.empurrar(canal[i]);
      return true;
    }
    // Reamostragem linear sobre [anterior, ...canal]
    const len = canal.length;
    let t = this.pos;
    while (t < len) {
      const i = Math.floor(t);
      const f = t - i;
      const a = i === 0 ? this.anterior : canal[i - 1];
      const b = canal[i];
      this.empurrar(a + (b - a) * f);
      t += this.razao;
    }
    this.pos = t - len;
    this.anterior = canal[len - 1];
    return true;
  }
}

registerProcessor("captura", Captura);
