/* SendPic 서비스 워커
   - Android "공유 → SendPic"(Web Share Target)
   - 화면 파일 캐시: /static/*?v=버전 은 바뀌지 않으므로 캐시 먼저(재방문이 바로 열림), 첫 화면(/)은 네트워크 먼저·오프라인이면 캐시
   - 파일 내려받기·API·받기 화면은 캐시하지 않음 */
var CACHE = "sp-shell-v1";
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) {
  e.waitUntil(caches.keys().then(function (ks) {
    return Promise.all(ks.filter(function (k) { return k.indexOf("sp-") === 0 && k !== CACHE; }).map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));
});
function trim(c) {   // 예전 버전 파일이 쌓이지 않게 최근 60개만
  return c.keys().then(function (ks) { return Promise.all(ks.slice(0, Math.max(0, ks.length - 60)).map(function (k) { return c.delete(k); })); });
}
self.addEventListener("fetch", function (e) {
  var rq = e.request, url = new URL(rq.url);
  if (rq.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname.indexOf("/static/") === 0 && url.search.indexOf("v=") >= 0) {
    e.respondWith(caches.open(CACHE).then(function (c) {
      return c.match(rq).then(function (hit) {
        return hit || fetch(rq).then(function (res) {
          if (res.ok) { c.put(rq, res.clone()); trim(c); }
          return res;
        });
      });
    }));
  } else if (rq.mode === "navigate" && url.pathname === "/") {
    e.respondWith(fetch(rq).then(function (res) {
      if (res.ok) { var cp = res.clone(); caches.open(CACHE).then(function (c) { c.put("/", cp); }); }
      // 서버가 업데이트로 다시 켜지는 몇 초(502~504, Cloudflare 52x): 오류 화면 대신 저장해 둔 첫 화면
      if (res.status >= 502) return caches.open(CACHE).then(function (c) { return c.match("/"); }).then(function (hit) { return hit || res; });
      return res;
    }).catch(function () {
      return caches.open(CACHE).then(function (c) { return c.match("/"); }).then(function (hit) { return hit || Response.error(); });
    }));
  }
});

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
