// Browser shim for window.api — used ONLY when running as a hosted web app
// (no Electron preload). In the desktop build, preload.js has already defined
// window.api before this runs, so this file no-ops.
//
// It implements the exact same contract renderer.js expects, mapping native
// desktop affordances to browser ones:
//   - file dialogs   -> <input type="file">
//   - save dialog    -> Blob download
//   - help popouts   -> window.open
//   - auto-update    -> no-ops (the web app is always current)
(function () {
  if (window.api) return; // desktop: preload provided the real bridge

  // Hosted backend is same-origin; point the renderer's API_BASE at "/api".
  window.SMARTLABEL_API_BASE = "/api";

  function arrayBufferToBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    let binary = "";
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
  }

  function pickFile() {
    return new Promise((resolve) => {
      const input = document.createElement("input");
      input.type = "file";
      input.accept = ".csv,.txt,.xlsx";
      input.style.display = "none";
      document.body.appendChild(input);
      let settled = false;
      const finish = (val) => {
        if (settled) return;
        settled = true;
        input.remove();
        resolve(val);
      };

      input.addEventListener("change", () => {
        const file = input.files && input.files[0];
        if (!file) return finish(null);
        const name = file.name;
        const reader = new FileReader();
        if (/\.xlsx$/i.test(name)) {
          reader.onload = () => finish({ kind: "xlsx", name, base64: arrayBufferToBase64(reader.result) });
          reader.onerror = () => finish(null);
          reader.readAsArrayBuffer(file);
        } else {
          reader.onload = () => finish({ kind: "text", name, text: String(reader.result) });
          reader.onerror = () => finish(null);
          reader.readAsText(file);
        }
      });

      // The file dialog fires no "cancel" event; resolve null when the window
      // regains focus without a selection.
      window.addEventListener("focus", function onFocus() {
        window.removeEventListener("focus", onFocus);
        setTimeout(() => {
          if (!settled && (!input.files || input.files.length === 0)) finish(null);
        }, 350);
      });

      input.click();
    });
  }

  function downloadBlob(buffer, filename) {
    const blob = new Blob([buffer], { type: "application/pdf" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }

  window.api = {
    savePdf: (buffer) => {
      downloadBlob(buffer, "warehouse_labels.pdf");
      // Returning a truthy "path" drives the success overlay.
      return Promise.resolve("Downloads / warehouse_labels.pdf");
    },
    openSpreadsheet: () => pickFile(),

    openGuide: () => { window.open("/guide.html", "_blank", "noopener"); return Promise.resolve(true); },
    openExamples: () => { window.open("/examples.html", "_blank", "noopener"); return Promise.resolve(true); },
    openPromptGuide: () => { window.open("/prompt-guide.html", "_blank", "noopener"); return Promise.resolve(true); },

    listExamples: async () => {
      try {
        const r = await fetch("/api/examples");
        return await r.json();
      } catch {
        return [];
      }
    },
    downloadExample: (name) => {
      const a = document.createElement("a");
      a.href = "/examples/" + encodeURIComponent(name);
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      return Promise.resolve(name);
    },

    appVersion: async () => {
      try {
        const r = await fetch("/api/version");
        return (await r.json()).version || "web";
      } catch {
        return "web";
      }
    },
    // No auto-update in the hosted build — it's always current.
    checkForUpdate: () => Promise.resolve({ ok: true, hasUpdate: false }),
    downloadUpdate: () => Promise.resolve({ ok: true }),
    installUpdate: () => Promise.resolve(),
    onUpdateEvent: () => () => {},
  };
})();
