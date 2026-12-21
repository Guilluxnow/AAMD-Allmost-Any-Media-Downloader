const BASE_URL = "http://127.0.0.1:58765";
const api = typeof browser !== "undefined" ? browser : chrome;

const connEl = document.getElementById("conn");
const urlBox = document.getElementById("url-box");
const chkPlaylist = document.getElementById("chk-playlist");
const plBadge = document.getElementById("pl-badge");
const feedbackEl = document.getElementById("feedback");
const btnCookies = document.getElementById("btn-cookies");

const buttons = {
  analyze: document.getElementById("btn-analyze"),
  video: document.getElementById("btn-video"),
  mp4: document.getElementById("btn-mp4"),
  mp3: document.getElementById("btn-mp3"),
  aac: document.getElementById("btn-aac")
};

let currentUrl = "";
let appOnline = false;

function setButtonsEnabled(enabled) {
  for (const btn of Object.values(buttons)) {
    btn.disabled = !enabled;
  }
}

function sendRuntimeMessage(payload) {
  if (typeof browser !== "undefined") {
    return browser.runtime.sendMessage(payload);
  }
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage(payload, (resp) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message));
      } else {
        resolve(resp);
      }
    });
  });
}

async function init() {
  try {
    const tabs = await api.tabs.query({ active: true, currentWindow: true });
    const tab = tabs && tabs[0];
    if (tab && tab.url && /^https?:\/\//i.test(tab.url)) {
      currentUrl = tab.url;
      urlBox.textContent = currentUrl;

      if (/\/playlist\b/i.test(currentUrl)) {
        chkPlaylist.checked = true;
        plBadge.textContent = "(détectée)";
      } else if (/[?&]list=/i.test(currentUrl)) {
        plBadge.textContent = "(présente dans l'URL)";
      }
    } else {
      urlBox.textContent = "Onglet non compatible (http/https requis).";
    }
  } catch (_e) {
    urlBox.textContent = "Impossible de lire l'URL de l'onglet.";
  }

  try {
    const resp = await fetch(`${BASE_URL}/ping`);
    if (resp.ok) {
      appOnline = true;
      connEl.textContent = "🟢 Connecté à Video Downloader";
    } else {
      connEl.textContent = "🟡 App arrêtée (démarrage auto au clic)";
    }
  } catch (_e) {
    connEl.textContent = "🟡 App arrêtée (démarrage auto au clic)";
  }

  setButtonsEnabled(Boolean(currentUrl));
}

async function sendAction(action, format) {
  if (!currentUrl) return;
  setButtonsEnabled(false);
  btnCookies.disabled = true;
  feedbackEl.textContent = appOnline
    ? "Synchronisation et envoi..."
    : "Démarrage de l'application puis envoi...";

  try {
    const res = await sendRuntimeMessage({
      type: "ENQUEUE_WITH_AUTOSTART",
      url: currentUrl,
      action,
      format,
      playlist: chkPlaylist.checked
    });

    if (res && res.ok) {
      appOnline = true;
      connEl.textContent = "🟢 Connecté à Video Downloader";
      feedbackEl.textContent = res.started
        ? "✅ Application démarrée et lien envoyé !"
        : "✅ Envoyé à l'application !";
      setTimeout(() => window.close(), 800);
    } else {
      feedbackEl.textContent = "❌ " + (res?.error || "Échec de l'envoi.");
      setButtonsEnabled(true);
      btnCookies.disabled = false;
    }
  } catch (err) {
    feedbackEl.textContent = "❌ " + err.message;
    setButtonsEnabled(true);
    btnCookies.disabled = false;
  }
}

btnCookies.addEventListener("click", async () => {
  btnCookies.disabled = true;
  feedbackEl.textContent = "Lecture et envoi des cookies YouTube...";
  try {
    const res = await sendRuntimeMessage({ type: "SYNC_YOUTUBE_COOKIES" });
    if (res && res.ok) {
      appOnline = true;
      connEl.textContent = "🟢 Connecté à Video Downloader";
      feedbackEl.textContent = res.loggedIn
        ? `🍪 ${res.count} cookies YouTube synchronisés (session connectée).`
        : `⚠️ ${res.count} cookies envoyés, mais vous ne semblez pas connecté sur youtube.com.`;
    } else {
      feedbackEl.textContent = "❌ " + (res?.error || "Échec de synchronisation.");
    }
  } catch (err) {
    feedbackEl.textContent = "❌ " + err.message;
  } finally {
    btnCookies.disabled = false;
  }
});

buttons.analyze.addEventListener("click", () => sendAction("analyze", "video"));
buttons.video.addEventListener("click", () => sendAction("download", "video"));
buttons.mp4.addEventListener("click", () => sendAction("download", "mp4"));
buttons.mp3.addEventListener("click", () => sendAction("download", "mp3"));
buttons.aac.addEventListener("click", () => sendAction("download", "aac"));

init();