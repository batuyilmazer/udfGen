(function () {
  "use strict";

  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const drop = document.getElementById("drop");
  const input = document.getElementById("file-input");
  const list = document.getElementById("files");
  const remainingEl = document.getElementById("remaining");
  const queue = [];
  let busy = false;

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function addFiles(files) {
    for (const file of files) {
      const item = el("li", "file");
      const head = el("div", "file-head");
      head.append(el("span", "file-name", file.name));
      const status = el("span", "file-status", "Sırada");
      head.append(status);
      item.append(head);
      list.prepend(item);
      queue.push({ file, item, status });
    }
    run();
  }

  async function run() {
    if (busy) return;
    busy = true;
    while (queue.length) {
      await convert(queue.shift());
    }
    busy = false;
  }

  function filenameFrom(response, fallback) {
    const cd = response.headers.get("Content-Disposition") || "";
    const star = /filename\*=UTF-8''([^;]+)/i.exec(cd);
    if (star) {
      try { return decodeURIComponent(star[1]); } catch (e) { /* ignore */ }
    }
    return fallback.replace(/\.[^.]+$/, "") + ".udf";
  }

  async function convert(job) {
    const { file, item, status } = job;
    status.textContent = "";
    status.append(el("span", "spinner"), document.createTextNode("Dönüştürülüyor"));
    const body = new FormData();
    body.append("file", file, file.name);
    let response;
    try {
      response = await fetch("/api/convert", {
        method: "POST",
        body,
        headers: { "X-CSRF-Token": csrf },
        credentials: "same-origin",
      });
    } catch (e) {
      fail(item, status, "Sunucuya ulaşılamadı. İnternet bağlantınızı kontrol edin.");
      return;
    }
    const remaining = response.headers.get("X-RateLimit-Remaining");
    if (remainingEl && remaining !== null) remainingEl.textContent = remaining;

    if (!response.ok) {
      let message = "Dönüştürme başarısız oldu.";
      try { message = (await response.json()).error || message; } catch (e) { /* ignore */ }
      fail(item, status, message);
      return;
    }

    const blob = await response.blob();
    const name = filenameFrom(response, file.name);
    const url = URL.createObjectURL(blob);
    item.classList.add("done");
    status.textContent = "Hazır";

    const msg = el("div", "file-msg");
    const link = el("a", "download", name + " dosyasını indir");
    link.href = url;
    link.download = name;
    msg.append(link);
    item.append(msg);

    let warnings = [];
    try { warnings = JSON.parse(decodeURIComponent(response.headers.get("X-Conversion-Warnings") || "%5B%5D")); } catch (e) { /* ignore */ }
    if (warnings.length) {
      const ul = el("ul", "file-warnings");
      for (const w of warnings) ul.append(el("li", null, w));
      item.append(ul);
    }
    link.click();
  }

  function fail(item, status, message) {
    item.classList.add("failed");
    status.textContent = "Hata";
    item.append(el("div", "file-msg error", message));
  }

  input.addEventListener("change", () => {
    addFiles(input.files);
    input.value = "";
  });
  drop.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); }
  });
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => {
    e.preventDefault();
    drop.classList.add("over");
  }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => {
    e.preventDefault();
    drop.classList.remove("over");
  }));
  drop.addEventListener("drop", (e) => {
    if (e.dataTransfer && e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  });
})();
