// Fecha os menus com Esc, ao clicar fora ou ao sair deles com o teclado.
// Sem JavaScript, eles abrem e fecham pelo próprio botão.
(() => {
  const menus = [...document.querySelectorAll("details.c-menu")];

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const open = menus.find((menu) => menu.open);
    if (!open) return;
    const hadFocus = open.contains(document.activeElement);
    open.open = false;
    if (hadFocus) open.querySelector("summary").focus();
  });

  document.addEventListener("click", (event) => {
    menus.forEach((menu) => {
      // Um link pode levar a outro ponto desta mesma página.
      if (!menu.contains(event.target) || event.target.closest("a")) menu.open = false;
    });
  });

  menus.forEach((menu) => {
    menu.addEventListener("focusout", (event) => {
      if (event.relatedTarget && !menu.contains(event.relatedTarget)) menu.open = false;
    });
  });
})();
