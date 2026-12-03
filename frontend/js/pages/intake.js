/* 冷链跨段 · 到件收货（coldspan-11：精确温区码口 + 旁路指纹集错区条） */
(function () {
  async function loadBypass() {
    const host = document.getElementById("bypass-table");
    const reconEl = document.getElementById("bypass-recon");
    if (!host) return;
    let fps = [];
    try {
      const data = await CS.api("GET", "/api/intake/bypass/fingerprints");
      fps = data.items || [];
    } catch (e) {
      host.innerHTML =
        '<p class="empty">旁路指纹读口失败：' + CS.esc(e.message || e) + "</p>";
      return;
    }
    if (!fps.length) {
      host.innerHTML =
        '<p class="empty">暂无错区旁路条；提交温区码不匹配的正式收货后，' +
        "影子将同事务双写进入中转旁路账册与本指纹集。</p>";
    } else {
      let html =
        '<table class="bypass-table"><thead><tr>' +
        "<th>旁路指纹</th><th>箱号</th><th>错廊</th><th>箱面精确码</th>" +
        "<th>廊挂精确码</th><th>命中</th><th>状态</th><th>收货拒因</th>" +
        "</tr></thead><tbody>";
      for (const f of fps) {
        html +=
          "<tr>" +
          `<td>${CS.esc(f.fingerprint)}</td>` +
          `<td>${CS.esc(f.box_code)}</td>` +
          `<td>${CS.esc(f.lane_code)}</td>` +
          `<td><span class="zone-code-chip">${CS.esc(f.box_zone_code)}</span></td>` +
          `<td><span class="zone-code-chip">${CS.esc(f.lane_zone_code)}</span></td>` +
          `<td>${CS.esc(f.hit_count)}</td>` +
          `<td>${CS.statusBadge(f.status)}</td>` +
          `<td class="reason-cell">${CS.esc(f.reason)}</td>` +
          "</tr>";
      }
      html += "</tbody></table>";
      host.innerHTML = html;
    }
    if (reconEl) {
      try {
        const rec = await CS.api("GET", "/api/intake/bypass/reconcile");
        const lines = [
          `影子对账：${rec.balanced ? "平衡 ✅" : "不平衡 ❌"}　账册影子 ${rec.ledger_total} 笔 / 指纹条 ${rec.fingerprint_total} 条`,
          ...(rec.rows || []).map(
            (r) =>
              `${r.fingerprint}: 账册 ${r.ledger_count} = 指纹命中 ${r.fingerprint_hit_count} ` +
              (r.balanced ? "平衡" : "不平")
          ),
        ];
        reconEl.textContent = lines.join("\n");
        reconEl.classList.toggle("bypass-ok", !!rec.balanced);
        reconEl.classList.toggle("bypass-bad", !rec.balanced);
      } catch (e) {
        reconEl.textContent = "影子对账读口失败：" + (e.message || e);
      }
    }
  }

  CS.bindPage({
    active: "intake",
    apiBase: "/api/intake",
    preferredKeys: [
      "id",
      "lot_no",
      "box_code",
      "lane_code",
      "zone_code",
      "product_sku",
      "qty",
      "status",
    ],
    formMap: {
      qty: (v) => Number(v),
    },
    afterReload: loadBypass,
    refreshOnError: true,
  });

  document
    .getElementById("btn-bypass-refresh")
    ?.addEventListener("click", () => loadBypass());
})();
