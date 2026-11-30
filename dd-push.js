/* Loaded on every Streamlit page (nginx adds the tag). Clears the Home Screen badge
 * when the app is opened/shown, keeps the push service worker registered, and makes the
 * in-app Notifications link open inside the Home Screen app. */
(function () {
  function clearBadge() {
    try { if (navigator.clearAppBadge) navigator.clearAppBadge(); } catch (e) {}
    try {
      if ("serviceWorker" in navigator) {
        navigator.serviceWorker.getRegistration("/").then(function (reg) {
          if (reg && reg.active) reg.active.postMessage({ type: "clear" });
        }).catch(function () {});
      }
    } catch (e) {}
  }
  if ("serviceWorker" in navigator && window.Notification && Notification.permission === "granted") {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(function () {});
  }
  clearBadge();
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") clearBadge(); });
  window.addEventListener("pageshow", clearBadge);
  document.addEventListener("click", function (e) {
    var a = e.target && e.target.closest ? e.target.closest('a[href="/notifications"]') : null;
    if (a) { e.preventDefault(); e.stopPropagation(); window.location.href = "/notifications"; }
  }, true);
})();
