const BASE_URL = "http://127.0.0.1:58765";
const NATIVE_HOST_NAME = "com.videodownloader.bridge";
const api = typeof browser !== "undefined" ? browser : chrome;

const MENU_ITEMS = [
  { id: "dl-video", title: "Vidéo (Meilleure qualité)", action: "download", format: "video", playlist: false },
  { id: "dl-mp4", title: "Vidéo (MP4 compatible)", action: "download", format: "mp4", playlist: false },
  { id: "dl-mp3", title: "Audio MP3 (192 kbps)", action: "download", format: "mp3", playlist: false },
  { id: "dl-aac", title: "Audio AAC (192 kbps)", action: "download", format: "aac", playlist: false },
  { id: "sep-1", type: "separator" },
  { id: "dl-pl-video", title: "Playlist entière • Vidéo", action: "download", format: "video", playlist: true },
  { id: "dl-pl-mp4", title: "Playlist entière • MP4", action: "download", format: "mp4", playlist: true },
  { id: "dl-pl-mp3", title: "Playlist entière • Audio MP3", action: "download", format: "mp3", playlist: true },
  { id: "dl-pl-aac", title: "Playlist entière • Audio AAC", action: "download", format: "aac", playlist: true },
  { id: "sep-2", type: "separator" },
  { id: "dl-analyze", title: "Préanalyser dans l'app", action: "analyze", format: "video", playlist: false }
];

let launchPromise = null;

function clearMenus() {
  return new Promise((resolve) => {
    try {
      const maybePromise = api.contextMenus.removeAll(() => {
        void api.runtime?.lastError;
        resolve();
      });
      if (maybePromise && typeof maybePromise.then === "function") {
        maybePromise.then(resolve, resolve);
      }
    } catch (_e) {
      Promise.resolve(api.contextMenus.removeAll()).then(resolve, resolve);
    }
  });
}

async function setupMenus() {
  await clearMenus();
  api.contextMenus.create({
    id: "ytdl-root",
    title: "Télécharger avec Video Downloader",
    contexts: ["page", "link", "video"]
  });
  for (const item of MENU_ITEMS) {
    if (item.type === "separator") {
      api.contextMenus.create({
        id: item.id,
        parentId: "ytdl-root",
        type: "separator",
        contexts: ["page", "link", "video"]
      });
    } else {
      api.contextMenus.create({
        id: item.id,
        parentId: "ytdl-root",
        title: item.title,
        contexts: ["page", "link", "video"]
      });
    }
  }
}

api.runtime.onInstalled.addListener(() => { setupMenus(); });
if (api.runtime.onStartup) {
  api.runtime.onStartup.addListener(() => { setupMenus(); });
}

function resolveTargetUrl(info, tab) {
  if (info.linkUrl && /^https?:\/\//i.test(info.linkUrl)) return info.linkUrl;
  if (info.srcUrl && /^https?:\/\//i.test(info.srcUrl)) return info.srcUrl;
  if (info.pageUrl && /^https?:\/\//i.test(info.pageUrl)) return info.pageUrl;
  if (tab && tab.url && /^https?:\/\//i.test(tab.url)) return tab.url;
  return null;
}

async function flashBadge(text, color, durationMs = 3000) {
  if (!api.action) return;
  try {
    await api.action.setBadgeBackgroundColor({ color });
    await api.action.setBadgeText({ text });
    if (durationMs > 0) {
      setTimeout(() => {
        api.action.setBadgeText({ text: "" }).catch(() => {});
      }, durationMs);
    }
  } catch (_e) {}
}

function sendNativeStart() {
  if (typeof browser !== "undefined") {
    return browser.runtime.sendNativeMessage(NATIVE_HOST_NAME, { action: "start" });
  }
  return new Promise((resolve, reject) => {
    chrome.runtime.sendNativeMessage(NATIVE_HOST_NAME, { action: "start" }, (resp) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message));
      } else {
        resolve(resp);
      }
    });
  });
}

function delay(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

async function ensureAppRunning() {
  if (launchPromise) {
    return launchPromise;
  }

  launchPromise = (async () => {
    await sendNativeStart();

    // Attend jusqu'à 20 secondes que WSL + l'app Python démarrent et répondent sur /ping
    for (let i = 0; i < 40; i++) {
      await delay(500);
      try {
        const ping = await fetch(`${BASE_URL}/ping`);
        if (ping.ok) {
          await delay(200);
          return true;
        }
      } catch (_e) {}
    }
    throw new Error("L'application met trop de temps à démarrer.");
  })();

  try {
    return await launchPromise;
  } finally {
    launchPromise = null;
  }
}

async function postEnqueue(url, action, format, playlist) {
  const resp = await fetch(`${BASE_URL}/enqueue`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url, action, format, playlist })
  });
  if (!resp.ok) {
    throw new Error(`Erreur serveur HTTP ${resp.status}`);
  }
}

async function handleAutoStartAndEnqueue(url, action, format, playlist) {
  if (!url) {
    return { ok: false, error: "URL invalide." };
  }

  try {
    await postEnqueue(url, action, format, playlist);
    return { ok: true, started: false };
  } catch (_firstErr) {
    // L'application est éteinte : on la démarre via Native Messaging puis on renvoie la requête
    try {
      await ensureAppRunning();
      await postEnqueue(url, action, format, playlist);
      return { ok: true, started: true };
    } catch (launchErr) {
      return {
        ok: false,
        error: "Démarrage auto impossible (" + launchErr.message + "). Vérifiez l'installation du Native Host."
      };
    }
  }
}

api.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg && msg.type === "ENQUEUE_WITH_AUTOSTART") {
    handleAutoStartAndEnqueue(msg.url, msg.action, msg.format, Boolean(msg.playlist))
      .then((result) => sendResponse(result))
      .catch((err) => sendResponse({ ok: false, error: err.message }));
    return true;
  }
});

api.contextMenus.onClicked.addListener(async (info, tab) => {
  const item = MENU_ITEMS.find((m) => m.id === info.menuItemId);
  if (!item || item.type === "separator") return;

  const targetUrl = resolveTargetUrl(info, tab);
  if (!targetUrl) {
    await flashBadge("URL?", "#d93025");
    return;
  }

  await flashBadge("...", "#1a73e8", 0);
  const res = await handleAutoStartAndEnqueue(targetUrl, item.action, item.format, Boolean(item.playlist));
  if (res.ok) {
    await flashBadge("OK", "#1e8e3e");
  } else {
    await flashBadge("OFF", "#e37400");
  }
});