// Прослойка совместимости Nova. Добавляется в расширение при установке и
// выполняется раньше его собственного кода.
//
// В Qt WebEngine нет части API Chrome (кнопка на панели, контекстное меню,
// список вкладок...). Обычно расширение обращается к ним сразу при запуске и
// падает целиком. Здесь недостающее заменено заглушками: события никогда не
// срабатывают, «украшательства» молча ничего не делают, списки пусты, а то, что
// обязано дать результат, честно сообщает об ошибке. Существующие API не трогаем.
(() => {
  const chrome = globalThis.chrome;
  if (!chrome || !chrome.runtime || chrome.__nova) return;

  const event = () => {
    const set = new Set();
    return {
      addListener: f => { set.add(f); }, removeListener: f => { set.delete(f); },
      hasListener: f => set.has(f), hasListeners: () => set.size > 0,
    };
  };
  // Методы Chrome умеют и callback последним аргументом, и Promise
  const gives = value => (...args) => {
    const cb = args[args.length - 1];
    if (typeof cb === "function") { setTimeout(() => cb(value), 0); return undefined; }
    return Promise.resolve(value);
  };
  const fails = name => (...args) => {
    const cb = args[args.length - 1];
    if (typeof cb === "function") { setTimeout(() => cb(undefined), 0); return undefined; }
    return Promise.reject(new Error(name + " is not supported in Nova"));
  };

  const define = (space, { events = [], quiet = [], values = {}, errors = [], consts = {} }) => {
    let target = chrome[space];
    if (!target) {
      target = {};
      try { Object.defineProperty(chrome, space, { value: target, configurable: true, writable: true }); }
      catch { return; }
    }
    const add = (key, value) => {
      if (target[key] === undefined) { try { target[key] = value; } catch { /* только чтение */ } }
    };
    for (const k of events) add(k, event());
    for (const k of quiet) add(k, gives(undefined));
    for (const k of Object.keys(values)) add(k, gives(values[k]));
    for (const k of errors) add(k, fails(space + "." + k));
    for (const k of Object.keys(consts)) add(k, consts[k]);
  };

  define("action", {
    events: ["onClicked", "onUserSettingsChanged"],
    quiet: ["setBadgeText", "setBadgeBackgroundColor", "setBadgeTextColor", "setIcon", "setTitle",
            "setPopup", "enable", "disable"],
    values: { getBadgeText: "", getTitle: "", getPopup: "", isEnabled: true,
              getUserSettings: { isOnToolbar: true } },
    errors: ["openPopup"],
  });
  define("tabs", {
    events: ["onActivated", "onAttached", "onCreated", "onDetached", "onHighlighted", "onMoved",
             "onRemoved", "onReplaced", "onUpdated", "onZoomChange"],
    values: { query: [], getZoom: 1 },
    errors: ["get", "getCurrent", "create", "remove", "reload", "sendMessage", "captureVisibleTab",
             "move", "duplicate", "highlight", "setZoom", "detectLanguage"],
    consts: { TAB_ID_NONE: -1 },
  });
  define("windows", {
    events: ["onCreated", "onRemoved", "onFocusChanged", "onBoundsChanged"],
    values: { getAll: [] },
    errors: ["get", "getCurrent", "getLastFocused", "create", "update", "remove"],
    consts: { WINDOW_ID_NONE: -1, WINDOW_ID_CURRENT: -2 },
  });
  // Меню и команды в Chrome есть, только если расширение их запросило
  const manifest = chrome.runtime.getManifest();
  const asked = new Set(manifest.permissions || []);
  if (asked.has("contextMenus")) {
    define("contextMenus", { events: ["onClicked"], quiet: ["update", "remove", "removeAll"] });
    if (!chrome.contextMenus.create) {
      let n = 0;
      chrome.contextMenus.create = (props, cb) => {
        if (typeof cb === "function") setTimeout(cb, 0);
        return (props && props.id) || ++n;
      };
    }
  }
  if (manifest.commands) define("commands", { events: ["onCommand"], values: { getAll: [] } });
  if (asked.has("notifications")) {
    define("notifications", {
      events: ["onClicked", "onClosed", "onButtonClicked"],
      values: { create: "", update: false, clear: false, getAll: {} },
    });
  }
  if (asked.has("webNavigation")) {
    define("webNavigation", {
      events: ["onBeforeNavigate", "onCommitted", "onCompleted", "onDOMContentLoaded", "onErrorOccurred",
               "onCreatedNavigationTarget", "onHistoryStateUpdated", "onReferenceFragmentUpdated"],
      values: { getAllFrames: [], getFrame: null },
    });
  }
  if (asked.has("cookies")) {
    define("cookies", { events: ["onChanged"], values: { get: null, getAll: [], getAllCookieStores: [] },
                        errors: ["set", "remove"] });
  }
  if (asked.has("scripting")) {
    define("scripting", {
      values: { getRegisteredContentScripts: [] },
      errors: ["executeScript", "insertCSS", "removeCSS", "registerContentScripts",
               "unregisterContentScripts", "updateContentScripts"],
    });
  }
  define("permissions", {
    events: ["onAdded", "onRemoved"],
    values: { contains: false, request: false, remove: false, getAll: { permissions: [...asked], origins: [] } },
  });
  try { Object.defineProperty(chrome, "__nova", { value: true }); } catch { /* не страшно */ }
})();
