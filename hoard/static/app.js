// A filter or sort chosen in the games toolbar applies at once, without a button.
document.addEventListener("change", (event) => {
  const select = event.target.closest("form.toolbar select");
  if (select) {
    select.form.requestSubmit();
  }
});

// Copy a ready-made download command to the clipboard (buttons are made by _row.html).
function quote(text) {
  return "'" + text.replace(/'/g, "'\\''") + "'";
}

function command(tool, url, name) {
  if (tool === "wget") {
    return "wget -c -O " + quote(name) + " " + quote(url);
  }
  return "aria2c -c -o " + quote(name) + " " + quote(url);
}

document.addEventListener("click", async (event) => {
  const button = event.target.closest("button.cmd");
  if (!button) {
    return;
  }
  event.preventDefault();
  const url = new URL(button.dataset.path, window.location.origin).href;
  const text = command(button.dataset.tool, url, button.dataset.name);
  const label = button.textContent;
  try {
    await navigator.clipboard.writeText(text);
    button.textContent = "copied";
  } catch (e) {
    // The clipboard needs a secure page (HTTPS or localhost); show the command instead.
    window.prompt("Copy this command:", text);
  }
  setTimeout(() => { button.textContent = label; }, 1500);
});
