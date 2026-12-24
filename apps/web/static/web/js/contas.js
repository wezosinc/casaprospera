// Mostra os campos de cartão só quando o tipo é Cartão de Crédito.
// Sem JavaScript, eles ficam visíveis em um grupo identificado.
(() => {
  const type = document.getElementById("id_type");
  const card = document.getElementById("card-fields");
  if (!type || !card) return;

  const update = () => {
    card.hidden = type.value !== "CREDIT_CARD";
  };

  type.addEventListener("change", update);
  window.addEventListener("pageshow", update);
  update();
})();
