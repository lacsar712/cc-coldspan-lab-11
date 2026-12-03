/* 冷链跨段 · 廊道名册（coldspan-11：精确温区码温区灯） */
(function () {
  async function loadZoneLight() {
    const out = document.getElementById("zone-light-out");
    const detail = document.getElementById("zone-light-detail");
    const boxEl = document.getElementById("zone-light-box");
    if (!out) return;
    const box = ((boxEl && boxEl.value) || "樊冷箱14").trim();
    try {
      const data = await CS.api(
        "GET",
        "/api/lanes/zone-light?box=" + encodeURIComponent(box)
      );
      const l = data.light || {};
      const cls = l.match ? "match" : l.light === "无正式" ? "none" : "mismatch";
      const verdict = l.match ? "匹配" : `错配/不匹配（${l.light || "无灯"}）`;
      out.innerHTML =
        '<div class="zone-light-box">' +
        `<span class="zone-lamp ${cls}" title="${CS.esc(l.light || "")}"></span>` +
        `<span class="zone-light-text">${CS.esc(box)} 温区灯：${CS.esc(verdict)}</span>` +
        `<span class="zone-light-reason">${CS.esc(l.reason || "")}</span>` +
        "</div>";
      if (detail) {
        detail.textContent = JSON.stringify(
          {
            box_code: l.box_code,
            light: l.light,
            match: l.match,
            required_zone_code: l.required_zone_code,
            lane_code: l.lane_code,
            actual_zone_code: l.actual_zone_code,
            carved_zone_code: l.carved_zone_code,
            temp_set_c: l.temp_set_c,
            read_set: l.read_set,
          },
          null,
          2
        );
      }
    } catch (e) {
      out.innerHTML =
        '<p class="empty">温区灯读口失败：' + CS.esc(e.message || e) + "</p>";
    }
  }

  CS.bindPage({
    active: "lanes",
    apiBase: "/api/lanes",
    preferredKeys: [
      "id",
      "lane_code",
      "zone_name",
      "zone_code",
      "temp_set_c",
      "status",
      "note",
    ],
    formMap: {
      temp_set_c: (v) => Number(v),
    },
    afterReload: loadZoneLight,
  });

  document
    .getElementById("btn-zone-light")
    ?.addEventListener("click", loadZoneLight);
})();
