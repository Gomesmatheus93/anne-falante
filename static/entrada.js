// Ane ao vivo — "entrada digital": a Ane se materializa no palco na primeira deixa do Flávio.
// Antes: painel escuro com "ANE" pulsando (a avatar ao vivo já está conectada, só escondida).
// Disparo: quando chega a primeira resposta da Ane à deixa, quando ela começa a falar
// (garantia) ou pela tecla E. A tecla R (reiniciar conversa) arma a entrada de novo, para ensaiar.
"use strict";

(() => {
  const DURACAO_MS = 2600;
  const ent = { habilitada: false, armada: false };
  const corpo = document.body;

  fetch("/api/avatar", { cache: "no-store" }).then((r) => r.json()).then((c) => {
    ent.habilitada = !!c.entrada_digital;
  }).catch(() => {});

  function armar() {
    if (!ent.habilitada) return;
    ent.armada = true;
    corpo.classList.remove("entrando");
    corpo.classList.add("aguardando-entrada");
  }

  function disparar() {
    if (!ent.armada) return;
    ent.armada = false;
    corpo.classList.remove("aguardando-entrada");
    void corpo.offsetWidth;                 // reinicia as animações CSS
    corpo.classList.add("entrando");
    setTimeout(() => corpo.classList.remove("entrando"), DURACAO_MS);
  }

  // Garantia: se a Ane começar a falar antes do disparo, ela aparece na hora.
  (function vigiar() {
    if (ent.armada && typeof est !== "undefined" && est.tocando) disparar();
    requestAnimationFrame(vigiar);
  })();

  document.addEventListener("keydown", (e) => {
    if (e.repeat || typeof est === "undefined" || !est.iniciado) return;
    if (e.code === "KeyE") disparar();
    else if (e.code === "KeyR") armar();    // reiniciar conversa = ensaiar a entrada de novo
  });

  window.aneEntrada = { armar, disparar, armada: () => ent.armada };
})();
