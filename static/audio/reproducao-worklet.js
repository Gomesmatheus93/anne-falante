// Reprodução da voz da Ane: fila de amostras Float32 que pode ser esvaziada instantaneamente
// (interrupção). Informa o nível (RMS) e se está tocando, para animação e para o portão anti-eco.
class Reproducao extends AudioWorkletProcessor {
  constructor() {
    super();
    this.fila = [];       // lista de Float32Array
    this.offset = 0;      // posição dentro de fila[0]
    this.tocando = false;
    this.contador = 0;
    this.somaQuad = 0;
    this.nAmostras = 0;
    this.port.onmessage = (e) => {
      const m = e.data;
      if (m.tipo === "audio") this.fila.push(m.dados);
      else if (m.tipo === "limpar") { this.fila = []; this.offset = 0; }
    };
  }

  process(_entradas, saidas) {
    const saida = saidas[0][0];
    let i = 0;
    while (i < saida.length && this.fila.length) {
      const atual = this.fila[0];
      const n = Math.min(saida.length - i, atual.length - this.offset);
      for (let k = 0; k < n; k++) {
        const s = atual[this.offset + k];
        saida[i + k] = s;
        this.somaQuad += s * s;
      }
      i += n;
      this.offset += n;
      if (this.offset >= atual.length) { this.fila.shift(); this.offset = 0; }
    }
    for (; i < saida.length; i++) saida[i] = 0;
    this.nAmostras += saida.length;

    const tocandoAgora = this.fila.length > 0;
    if (tocandoAgora !== this.tocando) {
      this.tocando = tocandoAgora;
      this.port.postMessage({ tipo: tocandoAgora ? "inicio" : "fim" });
    }
    if (++this.contador >= 4) { // ~21 ms a 24 kHz (o queixo acompanha sílaba a sílaba)
      this.port.postMessage({ tipo: "nivel", rms: Math.sqrt(this.somaQuad / this.nAmostras), tocando: this.tocando });
      this.contador = 0; this.somaQuad = 0; this.nAmostras = 0;
    }
    return true;
  }
}

registerProcessor("reproducao", Reproducao);
