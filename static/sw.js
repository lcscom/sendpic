/* SendPic 서비스 워커 — Android "공유 → SendPic"(Web Share Target)만 처리. 다른 요청은 건드리지 않음(캐시 없음) */
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) { e.waitUntil(self.clients.claim()); });

function stash(value) {
  return new Promise(function (resolve, reject) {
    var rq = indexedDB.open("sendpic-share", 1);
    rq.onupgradeneeded = function () { rq.result.createObjectStore("items"); };
    rq.onerror = function () { reject(rq.error); };
    rq.onsuccess = function () {
      var tx = rq.result.transaction("items", "readwrite");
      tx.objectStore("items").put(value, "last");
      tx.oncomplete = function () { resolve(); };
      tx.onerror = function () { reject(tx.error); };
    };
  });
}

self.addEventListener("fetch", function (e) {
  var url = new URL(e.request.url);
  if (e.request.method !== "POST" || url.pathname !== "/share-target") return;
  e.respondWith(e.request.formData().then(function (fd) {
    var files = fd.getAll("files").filter(function (f) { return f && typeof f !== "string"; });
    var text = ["title", "text", "url"].map(function (k) { return fd.get(k); }).filter(Boolean).join("\n");
    return stash({ files: files, text: text, at: Date.now() });
  }).then(function () {
    return Response.redirect("/?share=1", 303);
  }, function () {
    return Response.redirect("/?e=share", 303);
  }));
});

// ---------------------------------------------------------------- 받기 알림 (웹 푸시)
self.addEventListener("push", function (e) {
  var d = {};
  try { d = e.data ? e.data.json() : {}; } catch (x) { d = { body: e.data && e.data.text() }; }
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
    // 화면을 보고 있으면 페이지가 이미 실시간으로 알려 주므로 알림을 띄우지 않음
    for (var i = 0; i < list.length; i++) if (list[i].focused && list[i].visibilityState === "visible") return;
    return self.registration.showNotification(d.title || "SendPic", {
      body: d.body || "", tag: d.tag || "sendpic", renotify: true, icon: "/static/icon-192.png", badge: "/static/icon-192.png",
      data: { url: d.url || "/" }
    });
  }));
});
self.addEventListener("notificationclick", function (e) {
  e.notification.close();
  var url = (e.notification.data && e.notification.data.url) || "/";
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) if ("focus" in list[i]) { list[i].navigate(url); return list[i].focus(); }
    return self.clients.openWindow(url);
  }));
});
