(function () {
  const form = document.getElementById("post-form");
  if (!form) return;

  const LIMITS = { instagram: 2200, linkedin: 3000 };
  const clientSelect = document.getElementById("client-select");
  const toggles = form.querySelectorAll(".net-toggle");
  const hint = document.getElementById("net-hint");
  const mainText = form.querySelector('textarea[name="text"]');
  const counters = document.getElementById("counters");
  const pvText = document.getElementById("pv-text");
  const pvName = document.getElementById("pv-name");
  const pvAvatar = document.getElementById("pv-avatar");
  const pvMedia = document.getElementById("pv-media");
  let activeTab = "text";

  // -- redes disponíveis por cliente --------------------------------------
  function applyClient() {
    const opt = clientSelect && clientSelect.selectedOptions[0];
    const nets = opt && opt.dataset.networks !== undefined ? opt.dataset.networks.split(",").filter(Boolean) : null;
    let missing = false;
    toggles.forEach((t) => {
      const input = t.querySelector("input");
      const ok = !nets || nets.includes(t.dataset.platform);
      t.classList.toggle("unavailable", !ok);
      input.disabled = !ok || form.querySelector("fieldset[disabled]") !== null;
      if (!ok) { input.checked = false; missing = true; }
    });
    if (hint) hint.hidden = !missing;
    if (opt && opt.value) {
      pvName.textContent = opt.textContent.trim();
      pvAvatar.style.background = opt.dataset.color || "";
    }
    update();
  }

  // -- texto por rede -----------------------------------------------------
  function textFor(platform) {
    const own = form.querySelector(`textarea[name="text_${platform}"]`);
    return (own && own.value.trim()) ? own.value : mainText.value;
  }

  function selectedNets() {
    return Array.from(toggles).filter((t) => t.querySelector("input").checked).map((t) => t.dataset.platform);
  }

  function update() {
    const nets = selectedNets();
    counters.innerHTML = "";
    nets.forEach((p) => {
      const n = [...textFor(p)].length;
      const lim = LIMITS[p];
      const span = document.createElement("span");
      const label = { facebook: "Facebook", instagram: "Instagram", linkedin: "LinkedIn" }[p];
      span.textContent = lim ? `${label}: ${n}/${lim}` : `${label}: ${n}`;
      if (lim && n > lim) span.className = "over";
      counters.appendChild(span);
    });
    const shown = activeTab === "text" ? mainText.value
      : textFor(activeTab.replace("text_", ""));
    pvText.textContent = shown;
  }

  form.querySelectorAll(".text-tabs button").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeTab = btn.dataset.tab;
      form.querySelectorAll(".text-tabs button").forEach((b) => b.classList.toggle("active", b === btn));
      form.querySelectorAll(".text-panel").forEach((p) => { p.hidden = p.dataset.panel !== activeTab; });
      update();
    });
  });
  form.querySelectorAll("textarea").forEach((t) => t.addEventListener("input", update));
  toggles.forEach((t) => t.querySelector("input").addEventListener("change", update));
  if (clientSelect) clientSelect.addEventListener("change", applyClient);

  // -- imagens novas: prévia + arrastar e soltar --------------------------
  const fileInput = document.getElementById("file-input");
  const drop = document.getElementById("dropzone");
  const previews = document.getElementById("new-previews");
  const existing = pvMedia ? Array.from(pvMedia.querySelectorAll("img")) : [];

  function showFiles() {
    previews.innerHTML = "";
    if (pvMedia) {
      pvMedia.innerHTML = "";
      existing.forEach((img) => pvMedia.appendChild(img));
    }
    Array.from(fileInput.files).forEach((f, i) => {
      const url = URL.createObjectURL(f);
      const fig = document.createElement("figure");
      fig.className = "media-item new";
      fig.innerHTML = `<img alt=""><figcaption>nova ${i + 1}</figcaption>`;
      fig.querySelector("img").src = url;
      previews.appendChild(fig);
      if (pvMedia) {
        const img = document.createElement("img");
        img.src = url;
        pvMedia.appendChild(img);
      }
    });
  }

  if (fileInput) {
    fileInput.addEventListener("change", showFiles);
    ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => {
      e.preventDefault(); drop.classList.add("drag");
    }));
    ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => {
      e.preventDefault(); drop.classList.remove("drag");
    }));
    drop.addEventListener("drop", (e) => {
      const dt = new DataTransfer();
      Array.from(fileInput.files).concat(Array.from(e.dataTransfer.files))
        .filter((f) => /\.(jpe?g|png)$/i.test(f.name))
        .forEach((f) => dt.items.add(f));
      fileInput.files = dt.files;
      showFiles();
    });
  }

  // Evita clique duplo em "Agendar" enquanto as imagens sobem.
  form.addEventListener("submit", (e) => {
    const btn = e.submitter;
    if (btn && btn.name === "action") {
      const hidden = document.createElement("input");
      hidden.type = "hidden"; hidden.name = "action"; hidden.value = btn.value;
      form.appendChild(hidden);
      setTimeout(() => form.querySelectorAll(".actions-bar button").forEach((b) => { b.disabled = true; }), 0);
    }
  });

  applyClient();
})();

// Mostra quantos arquivos foram escolhidos em qualquer área de upload.
document.querySelectorAll(".dropzone input[type=file]").forEach((input) => {
  const label = input.closest(".dropzone").querySelector("span");
  const original = label.innerHTML;
  input.addEventListener("change", () => {
    const n = input.files.length;
    label.innerHTML = n ? `<b>${n} imagem(ns) selecionada(s)</b> — clique para trocar` : original;
  });
});
