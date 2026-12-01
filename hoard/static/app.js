// A filter or sort chosen in the games toolbar applies at once, without a button.
document.addEventListener("change", (event) => {
  const select = event.target.closest("form.toolbar select");
  if (select) {
    select.form.requestSubmit();
  }
});
