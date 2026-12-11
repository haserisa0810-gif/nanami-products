/* 相性鑑定フォーム（2人分の入力・確認モーダル）。
 *
 * - 人物ブロックは [data-person="a"|"b"]。入力名は a_xxx / b_xxx。
 * - 出生時刻は unknown / approximate / exact の3択、出生地は domestic / overseas / unknown の3択。
 * - 非表示パネルの入力は disabled にして送信しない（サーバー側でも種別ごとに検証する）。
 * - 地図は海外を選んだ人物のブロックだけ、初めて表示されたときに作る。
 * - 確認モーダルで「作成する」を押すまで送信しない。
 */
(function () {
  "use strict";

  var form = document.getElementById("synastry-form");
  if (!form) return;
  var textNode = document.getElementById("synastry-form-text");
  var T = textNode ? JSON.parse(textNode.textContent) : {};
  var confirmed = false;

  function q(root, selector) { return root.querySelector(selector); }
  function qa(root, selector) { return Array.prototype.slice.call(root.querySelectorAll(selector)); }
  function checked(block, name) {
    var input = q(block, 'input[name="' + name + '"]:checked');
    return input ? input.value : "";
  }
  function setEnabled(el, enabled, required) {
    if (!el) return;
    el.disabled = !enabled;
    el.required = Boolean(enabled && required);
  }

  function syncPills(block) {
    qa(block, ".mode-pill").forEach(function (pill) {
      var input = q(pill, "input");
      pill.classList.toggle("is-active", Boolean(input && input.checked));
    });
  }

  function syncTime(block) {
    var p = block.dataset.person;
    var mode = checked(block, p + "_time_mode");
    var band = q(block, '[data-panel="time-band"]');
    var exact = q(block, '[data-panel="time-exact"]');
    if (band) band.hidden = mode !== "approximate";
    if (exact) exact.hidden = mode !== "exact";
    setEnabled(q(block, '[name="' + p + '_time_band"]'), mode === "approximate", true);
    setEnabled(q(block, '[name="' + p + '_birth_time"]'), mode === "exact", true);
  }

  function initMap(block) {
    var mount = q(block, '[data-role="map"]');
    if (!mount || mount.dataset.mapReady === "1" || typeof L === "undefined") return;
    var p = block.dataset.person;
    var latInput = q(block, '[name="' + p + '_lat"]');
    var lngInput = q(block, '[name="' + p + '_lng"]');
    if (!latInput || !lngInput) return;
    var startLat = parseFloat(latInput.value);
    var startLng = parseFloat(lngInput.value);
    var hasStart = !isNaN(startLat) && !isNaN(startLng);
    var map = L.map(mount, { worldCopyJump: true }).setView(hasStart ? [startLat, startLng] : [20, 0], hasStart ? 6 : 2);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 12,
      attribution: "&copy; OpenStreetMap contributors"
    }).addTo(map);
    var markerStyle = { radius: 8, color: "#8e6d44", weight: 2, fillColor: "#c9a36b", fillOpacity: 0.8 };
    var marker = hasStart ? L.circleMarker([startLat, startLng], markerStyle).addTo(map) : null;
    map.on("click", function (e) {
      var lat = Math.round(Math.max(-90, Math.min(90, e.latlng.lat)) * 1e6) / 1e6;
      var lng = Math.round(((((e.latlng.lng + 180) % 360) + 360) % 360 - 180) * 1e6) / 1e6;
      latInput.value = lat;
      lngInput.value = lng;
      if (marker) marker.setLatLng(e.latlng); else marker = L.circleMarker(e.latlng, markerStyle).addTo(map);
    });
    mount.dataset.mapReady = "1";
    setTimeout(function () { map.invalidateSize(); }, 50);
  }

  function syncPlace(block) {
    var p = block.dataset.person;
    var kind = checked(block, p + "_place_kind");
    var domestic = kind === "domestic";
    var overseas = kind === "overseas";
    var unknown = kind === "unknown";
    var panels = {
      domestic: q(block, '[data-panel="domestic"]'),
      overseas: q(block, '[data-panel="overseas"]'),
      timezone: q(block, '[data-panel="timezone"]')
    };
    if (panels.domestic) panels.domestic.hidden = !domestic;
    if (panels.overseas) panels.overseas.hidden = !overseas;
    if (panels.timezone) panels.timezone.hidden = domestic;
    var tzOverseas = q(block, '[data-role="tz-label-overseas"]');
    var tzUnknown = q(block, '[data-role="tz-label-unknown"]');
    var unknownNote = q(block, '[data-role="place-unknown-note"]');
    if (tzOverseas) tzOverseas.hidden = !overseas;
    if (tzUnknown) tzUnknown.hidden = !unknown;
    if (unknownNote) unknownNote.hidden = !unknown;
    setEnabled(q(block, '[name="' + p + '_prefecture"]'), domestic, true);
    setEnabled(q(block, '[name="' + p + '_city"]'), domestic, false);
    setEnabled(q(block, '[name="' + p + '_overseas_place"]'), overseas, true);
    setEnabled(q(block, '[name="' + p + '_lat"]'), overseas, true);
    setEnabled(q(block, '[name="' + p + '_lng"]'), overseas, true);
    var tzSelect = q(block, '[name="' + p + '_timezone"]');
    setEnabled(tzSelect, !domestic, true);
    var customActive = Boolean(!domestic && tzSelect && tzSelect.value === "__custom__");
    var customPanel = q(block, '[data-panel="timezone-custom"]');
    if (customPanel) customPanel.hidden = !customActive;
    setEnabled(q(block, '[name="' + p + '_timezone_custom"]'), customActive, true);
    if (overseas) initMap(block);
  }

  function normalizeDate(input) {
    var raw = (input.value || "").trim();
    var digits = raw.replace(/\D/g, "");
    if (/^\d{8}$/.test(digits) && !/^\d{4}-\d{2}-\d{2}$/.test(raw)) {
      input.value = digits.slice(0, 4) + "-" + digits.slice(4, 6) + "-" + digits.slice(6, 8);
    }
  }

  function validateDate(input) {
    normalizeDate(input);
    var value = (input.value || "").trim();
    var message = "";
    if (!value) {
      message = T.date_required || "";
    } else if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) {
      message = T.date_format || "";
    } else {
      var parts = value.split("-").map(Number);
      var date = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
      if (date.getUTCFullYear() !== parts[0] || date.getUTCMonth() !== parts[1] - 1 || date.getUTCDate() !== parts[2]) {
        message = T.date_invalid || "";
      } else if (input.name === "b_birth_date" && T.partner_date_max) {
        // お相手には会社の設立予定日なども入れられる（サーバー側の上限と同じ）。
        if (value > T.partner_date_max) message = T.date_far || "";
      } else if (date.getTime() > Date.now()) {
        message = T.date_future || "";
      }
    }
    input.setCustomValidity(message);
    return !message;
  }

  var blocks = qa(form, ".synastry-person[data-person]").filter(function (block) {
    return !block.classList.contains("is-fixed");
  });
  blocks.forEach(function (block) {
    var p = block.dataset.person;
    qa(block, 'input[name="' + p + '_time_mode"]').forEach(function (input) {
      input.addEventListener("change", function () { syncPills(block); syncTime(block); });
    });
    qa(block, 'input[name="' + p + '_place_kind"]').forEach(function (input) {
      input.addEventListener("change", function () { syncPills(block); syncPlace(block); });
    });
    var tzSelect = q(block, '[name="' + p + '_timezone"]');
    if (tzSelect) tzSelect.addEventListener("change", function () { syncPlace(block); });
    var dateInput = q(block, '[data-role="birth-date"]');
    if (dateInput) {
      dateInput.addEventListener("blur", function () { validateDate(dateInput); });
      dateInput.addEventListener("input", function () { dateInput.setCustomValidity(""); });
    }
    syncPills(block);
    syncTime(block);
    syncPlace(block);
  });

  function value(name) {
    var el = form.elements[name];
    return el && !el.disabled ? String(el.value || "").trim() : "";
  }
  function selectedText(name) {
    var el = form.elements[name];
    if (!el || el.disabled || !el.options || el.selectedIndex < 0) return "";
    return el.value ? el.options[el.selectedIndex].text : "";
  }
  function timezoneText(p) {
    return value(p + "_timezone") === "__custom__" ? value(p + "_timezone_custom") : selectedText(p + "_timezone");
  }

  function summary(p) {
    var fixed = q(form, '.synastry-person.is-fixed[data-person="' + p + '"]');
    if (fixed) {
      return {
        name: q(fixed, '[data-confirm-source="a_name"]').textContent.trim(),
        birth_date: q(fixed, '[data-confirm-source="a_birth_date"]').textContent.trim(),
        birth_time: q(fixed, '[data-confirm-source="a_birth_time"]').textContent.trim(),
        birth_place: q(fixed, '[data-confirm-source="a_birth_place"]').textContent.trim()
      };
    }
    var block = q(form, '.synastry-person[data-person="' + p + '"]');
    var timeMode = checked(block, p + "_time_mode");
    var placeKind = checked(block, p + "_place_kind");
    var time = T.unknown;
    if (timeMode === "exact") time = value(p + "_birth_time");
    if (timeMode === "approximate") time = (T.bands || {})[value(p + "_time_band")] || "";
    var place;
    if (placeKind === "domestic") {
      place = [selectedText(p + "_prefecture"), value(p + "_city")].filter(Boolean).join(" ");
    } else if (placeKind === "overseas") {
      place = value(p + "_overseas_place") + " (" + value(p + "_lat") + ", " + value(p + "_lng") + ") / " + timezoneText(p);
    } else {
      place = String(T.place_unknown || "{tz}").replace("{tz}", timezoneText(p));
    }
    return {
      name: value(p + "_name") || T.not_entered,
      birth_date: value(p + "_birth_date"),
      birth_time: time,
      birth_place: place
    };
  }

  function renderConfirm() {
    var host = document.getElementById("confirm-people");
    if (!host) return;
    host.textContent = "";
    [["a", T.person_a], ["b", T.person_b]].forEach(function (pair) {
      var data = summary(pair[0]);
      var section = document.createElement("section");
      section.className = "synastry-confirm-person";
      var h = document.createElement("h3");
      h.textContent = pair[1];
      section.appendChild(h);
      var dl = document.createElement("dl");
      dl.className = "confirm-list";
      [["name", T.name], ["birth_date", T.birth_date], ["birth_time", T.birth_time], ["birth_place", T.birth_place]].forEach(function (row) {
        var item = document.createElement("div");
        item.className = "confirm-item";
        var dt = document.createElement("dt");
        dt.textContent = row[1];
        var dd = document.createElement("dd");
        dd.textContent = data[row[0]] || T.not_entered;
        item.appendChild(dt);
        item.appendChild(dd);
        dl.appendChild(item);
      });
      section.appendChild(dl);
      if (T.today && /^\d{4}-\d{2}-\d{2}$/.test(data.birth_date) && data.birth_date > T.today) {
        var note = document.createElement("p");
        note.className = "error-text";
        note.textContent = T.future_date_note || "";
        section.appendChild(note);
      }
      host.appendChild(section);
    });
  }

  var modal = document.getElementById("submit-confirm-modal");
  function closeModal() { if (modal) modal.hidden = true; }

  // 吹き出しは短時間で消えるので、送信ボタンのすぐ上にも理由を残す。
  var errorBox = document.getElementById("synastry-form-error");
  function clearError() {
    if (errorBox) { errorBox.hidden = true; errorBox.textContent = ""; }
  }
  function showError() {
    var input = qa(form, "input, select").filter(function (el) { return el.willValidate && !el.checkValidity(); })[0];
    if (!errorBox || !input) return;
    var label = input.closest("label");
    var first = label && label.firstChild;
    var name = first && first.nodeType === 3 ? first.textContent.trim() : "";
    errorBox.textContent = (name ? name + ": " : "") + input.validationMessage;
    errorBox.hidden = false;
  }
  form.addEventListener("input", clearError);
  form.addEventListener("change", clearError);

  form.addEventListener("submit", function (event) {
    if (confirmed) return;
    event.preventDefault();
    clearError();
    qa(form, '[data-role="birth-date"]').forEach(function (input) {
      if (!input.disabled) validateDate(input);
    });
    if (!form.checkValidity()) {
      showError();
      form.reportValidity();
      return;
    }
    renderConfirm();
    if (modal) {
      modal.hidden = false;
      var create = document.getElementById("confirm-create");
      if (create) create.focus();
    }
  });

  qa(document, "[data-confirm-close]").forEach(function (el) { el.addEventListener("click", closeModal); });
  var editButton = document.getElementById("confirm-edit");
  if (editButton) editButton.addEventListener("click", closeModal);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && modal && !modal.hidden) closeModal();
  });

  var createButton = document.getElementById("confirm-create");
  if (createButton) {
    createButton.addEventListener("click", function () {
      confirmed = true;
      createButton.disabled = true;
      createButton.classList.add("is-loading");
      createButton.textContent = T.loading_button || createButton.textContent;
      if (editButton) editButton.disabled = true;
      var submit = q(form, ".submit-button");
      if (submit) { submit.disabled = true; submit.classList.add("is-loading"); }
      // form.submit() は submit イベントを発火しないので、確認モーダルは再表示されない。
      HTMLFormElement.prototype.submit.call(form);
    });
  }
})();
