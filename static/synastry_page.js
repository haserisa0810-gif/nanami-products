/* 相性鑑定ページ：RELATIONSHIP COMPANION。
 *
 * - 関係性・相談テーマは localStorage（トークン単位）にだけ保存し、サーバーへは送らない。
 * - 「AIに送る」は指示文＋YAMLを1つのTXTにまとめて Web Share する。
 *   ファイル共有できない端末ではテキスト共有、それも無理ならコピー/保存の手段を開く。
 * - 指示文の {{RELATIONSHIP}} / {{THEME_BLOCK}} の埋め込みは services/synastry_prompt.fill_prompt と同じ規則。
 */
(function () {
  "use strict";

  var dataNode = document.getElementById("synastry-page-data");
  if (!dataNode) return;
  var DATA = JSON.parse(dataNode.textContent);
  var TEXT = DATA.text || {};
  var RELATIONSHIP_PLACEHOLDER = "{{RELATIONSHIP}}";
  var THEME_PLACEHOLDER = "{{THEME_BLOCK}}";
  var STORAGE_KEY = "nanami-synastry:" + DATA.token;
  var mode = "reading";

  var relationshipSelect = document.getElementById("relationship-select");
  var themeInput = document.getElementById("theme-input");
  var yamlNode = document.getElementById("yaml-text");

  function loadState() {
    try {
      var raw = window.localStorage.getItem(STORAGE_KEY);
      return raw ? JSON.parse(raw) : {};
    } catch (e) {
      return {};
    }
  }
  function saveState() {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify({
        relationship: relationshipSelect ? relationshipSelect.value : "",
        theme: themeInput ? themeInput.value : "",
        mode: mode
      }));
    } catch (e) {
      /* プライベートブラウズ等で保存できなくても、ページ内では使える */
    }
  }

  function setStatus(message) {
    var status = document.getElementById("copy-status");
    if (!status) return;
    status.textContent = message || "";
    if (message) {
      setTimeout(function () { if (status.textContent === message) status.textContent = ""; }, 4000);
    }
  }

  function fillPrompt() {
    var template = (DATA.prompts || {})[mode] || "";
    var labels = DATA.relationship_labels || {};
    var key = relationshipSelect ? relationshipSelect.value : "";
    var label = labels[key] || labels.unspecified || "";
    var note = (themeInput ? themeInput.value : "").split(/\s+/).filter(Boolean).join(" ");
    var text = template.split(RELATIONSHIP_PLACEHOLDER).join(label);
    if (note) {
      var block = ((DATA.theme_templates || {})[mode] || "").split("{theme}").join(note);
      return text.split(THEME_PLACEHOLDER).join(block);
    }
    return text.split("\n" + THEME_PLACEHOLDER).join("");
  }

  function yamlText() {
    return yamlNode ? yamlNode.textContent : "";
  }

  function buildAiText() {
    return [fillPrompt(), "", "---", "", DATA.yaml_intro || "", "", "```yaml", yamlText().replace(/\s+$/, ""), "```"].join("\n") + "\n";
  }

  function fileName() {
    var today = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Tokyo", year: "numeric", month: "2-digit", day: "2-digit" })
      .format(new Date()).replace(/-/g, "");
    return "nanami_synastry_" + mode + "_" + today + ".txt";
  }

  function openFallback(message) {
    var details = document.getElementById("fallback-share");
    if (details) details.open = true;
    setStatus(message || TEXT.share_unavailable);
  }

  async function writeClipboard(text, message) {
    try {
      await navigator.clipboard.writeText(text);
    } catch (e) {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try { document.execCommand("copy"); } finally { area.remove(); }
    }
    setStatus(message);
  }

  function download(name, text) {
    var url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
    var a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  async function shareAi() {
    var text = buildAiText();
    if (typeof navigator.share !== "function") {
      openFallback();
      return;
    }
    var file = new File([text], fileName(), { type: "text/plain" });
    var canFile = false;
    try { canFile = Boolean(navigator.canShare && navigator.canShare({ files: [file] })); } catch (e) { canFile = false; }
    try {
      if (canFile) {
        // 指示文とYAMLはTXTの中にすべて入っているので、ファイルだけを渡す。
        await navigator.share({ title: TEXT.share_txt_title, files: [file] });
      } else {
        await navigator.share({ title: TEXT.share_text_title, text: text });
      }
    } catch (e) {
      if (e && e.name === "AbortError") return;
      openFallback();
    }
  }

  function selectMode(next) {
    mode = next === "consultation" ? "consultation" : "reading";
    Array.prototype.forEach.call(document.querySelectorAll(".synastry-mode-button"), function (button) {
      button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
    });
    var label = document.getElementById("selected-mode-label");
    var desc = document.getElementById("mode-description");
    if (label) label.textContent = mode === "consultation" ? TEXT.consultation_mode : TEXT.reading_mode;
    if (desc) desc.textContent = mode === "consultation" ? TEXT.consultation_mode_desc : TEXT.reading_mode_desc;
  }

  var state = loadState();
  if (relationshipSelect && state.relationship) {
    var known = Array.prototype.some.call(relationshipSelect.options, function (o) { return o.value === state.relationship; });
    if (known) relationshipSelect.value = state.relationship;
  }
  if (themeInput && typeof state.theme === "string") themeInput.value = state.theme;
  selectMode(state.mode);

  Array.prototype.forEach.call(document.querySelectorAll(".synastry-mode-button"), function (button) {
    button.addEventListener("click", function () { selectMode(button.dataset.mode); saveState(); });
  });
  if (relationshipSelect) relationshipSelect.addEventListener("change", saveState);
  if (themeInput) themeInput.addEventListener("input", saveState);

  var shareButton = document.getElementById("share-ai");
  if (shareButton) shareButton.addEventListener("click", shareAi);
  var copyButton = document.getElementById("copy-ai");
  if (copyButton) copyButton.addEventListener("click", function () { writeClipboard(buildAiText(), TEXT.copied); });
  var saveButton = document.getElementById("save-ai");
  if (saveButton) saveButton.addEventListener("click", function () { download(fileName(), buildAiText()); });
  var copyYaml = document.getElementById("copy-yaml");
  if (copyYaml) copyYaml.addEventListener("click", function () { writeClipboard(yamlText(), TEXT.yaml_copied); });

  // 追加購入で作った相性鑑定は、元の個人鑑定ページのカードから開けるよう、この端末にだけ記録する。
  if (DATA.base_token) {
    try {
      var key = "nanami-synastry-issued:" + DATA.base_token;
      var issued = JSON.parse(window.localStorage.getItem(key) || "[]");
      if (!Array.isArray(issued)) issued = [];
      issued = issued.filter(function (item) { return item && item.token !== DATA.token; });
      issued.unshift({ token: DATA.token, title: DATA.title });
      window.localStorage.setItem(key, JSON.stringify(issued.slice(0, 10)));
    } catch (e) {
      /* 保存できなくても相性鑑定ページの利用には影響しない */
    }
  }

  // テストから同じ組み立て結果を確認できるようにする（UIの動作には使わない）。
  window.__synastryBuildAiText = buildAiText;
})();
