// Mostra só as categorias do tipo escolhido. Sem JavaScript, a lista aparece
// inteira, separada em "Despesas" e "Receitas"; o servidor confere nos dois casos.
(() => {
  const type = document.getElementById("id_tx_type");
  const category = document.getElementById("id_category_id");
  if (!type || !category) return;

  const labels = { EXPENSE: "Despesas", INCOME: "Receitas" };
  const groups = [...category.querySelectorAll("optgroup")];
  const placeholder = category.options[0];
  const placeholderText = placeholder.textContent;

  const update = () => {
    const chosen = category.value;
    const visible = groups.filter((group) => group.label === labels[type.value]);
    groups.forEach((group) => group.remove());
    category.append(...visible);
    placeholder.textContent = visible.length
      ? placeholderText
      : "Nenhuma categoria deste tipo";
    category.value = chosen;
    if (category.selectedIndex === -1) category.value = "";
  };

  type.addEventListener("change", update);
  window.addEventListener("pageshow", update);
  update();
})();
