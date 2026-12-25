// Atualiza a conta do objetivo enquanto a pessoa digita. Quem calcula é o servidor.
// Sem JavaScript, o botão "Só calcular" mostra a mesma conta.
(() => {
  const openOnWideScreens = (root) => {
    if (!window.matchMedia("(min-width: 900px)").matches) return;
    root.querySelectorAll("details[data-open-wide]").forEach((item) => {
      item.open = true;
    });
  };
  openOnWideScreens(document);

  const form = document.querySelector("form[data-conta-form]");
  const box = form?.querySelector("[data-conta]");
  if (!box) return;
  const button = form.querySelector("button[name=calcular]");
  let timer;
  let request;

  const update = async () => {
    request?.abort();
    request = new AbortController();
    const data = new URLSearchParams(new FormData(form));
    data.set("calcular", "1");
    try {
      const response = await fetch(window.location.pathname, {
        method: "POST",
        body: data,
        headers: { "X-Requested-With": "fetch" },
        signal: request.signal,
      });
      // Sessão encerrada ou família trocada: o botão continua levando à resposta certa.
      if (!response.ok || response.redirected) return;
      const text = await response.text();
      if (text.includes("<html")) return;
      const wasOpen = box.querySelector("details")?.open;
      box.innerHTML = text;
      if (wasOpen) box.querySelector("details")?.setAttribute("open", "");
    } catch (error) {
      if (error.name !== "AbortError") throw error;
    }
  };

  form.addEventListener("input", (event) => {
    if (!/^(price|planned_|expected_return|return_period|pays_with)/.test(event.target.name)) return;
    clearTimeout(timer);
    timer = setTimeout(update, 500);
  });
  button.addEventListener("click", (event) => {
    event.preventDefault();
    clearTimeout(timer);
    update();
  });
  if (form.elements.planned_total.value) update();
})();
