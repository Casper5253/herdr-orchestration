(() => {
  "use strict";
  const stateEl = document.getElementById("spar-opinion-state");
  if (!stateEl) return;
  let state;
  try {
    state = JSON.parse(stateEl.content ? stateEl.content.textContent : stateEl.textContent || "");
  } catch (_error) {
    return;
  }
  if (!state || typeof state.review_id !== "string" || typeof state.page_id !== "string" || typeof state.revision !== "string") return;
  const optionEls = Array.from(document.querySelectorAll(".option[data-key], .answers li[data-key]"));
  if (!optionEls.length) return;
  const optionKeys = optionEls.map((el) => el.getAttribute("data-key") || "").filter(Boolean);
  const container = optionEls[0].closest(".options, .answers") || optionEls[0].parentElement;
  if (!container) return;

  const style = document.createElement("style");
  style.id = "spar-client-style";
  style.textContent = `
.option[data-key],.answers li[data-key]{cursor:pointer}
.option[data-key]:focus-visible,.answers li[data-key]:focus-visible{outline:3px solid var(--accent,#8c4f36);outline-offset:3px}
.option[data-spar-selected="true"],.answers li[data-spar-selected="true"]{outline:3px solid var(--accent,#8c4f36);outline-offset:2px;box-shadow:0 0 0 5px rgba(140,79,54,.12)}
.spar-choice-panel{margin:18px 0 0;padding:16px 18px;border:1px solid var(--rule,var(--line,#d9cfbd));border-radius:12px;background:rgba(255,253,248,.78);font:inherit;color:inherit}
.spar-choice-panel label{display:block;font-weight:650;margin:0 0 7px}
.spar-choice-panel textarea{display:block;width:100%;max-width:100%;box-sizing:border-box;margin:0 0 12px;padding:10px 11px;border:1px solid var(--rule,var(--line,#c9c1b2));border-radius:8px;background:#fff;color:inherit;font:inherit;line-height:1.45}
.spar-choice-actions{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.spar-choice-actions button{font:inherit;font-weight:650;padding:9px 22px;border:1px solid var(--accent,#1b2530);border-radius:8px;background:var(--accent,#1b2530);color:#fff;cursor:pointer}
.spar-choice-actions button:disabled{opacity:.6;cursor:default}
.spar-status{font-size:14px;color:var(--muted,#655f55)}
.spar-status[data-state="saved"]{color:var(--accent,#14532d);font-weight:650}
.spar-status[data-state="error"]{color:#9a2d16;font-weight:650}
.spar-status[data-state="pending"]{color:var(--muted,#655f55)}
`;
  document.head.appendChild(style);

  const panel = document.createElement("div");
  panel.className = "spar-choice-panel";
  const label = document.createElement("label");
  label.htmlFor = "spar-other-text";
  label.textContent = "Something else (optional)";
  const textarea = document.createElement("textarea");
  textarea.id = "spar-other-text";
  textarea.name = "other_text";
  textarea.maxLength = 2000;
  textarea.rows = 3;
  const actions = document.createElement("div");
  actions.className = "spar-choice-actions";
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "Save";
  const status = document.createElement("span");
  status.className = "spar-status";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  actions.appendChild(button);
  actions.appendChild(status);
  panel.appendChild(label);
  panel.appendChild(textarea);
  panel.appendChild(actions);
  container.parentNode.insertBefore(panel, container.nextSibling);
  const hint = document.querySelector(".hint");
  if (hint) hint.textContent = "Your choice is saved on this page and read by the team.";

  const persisted = state.persisted === true;
  const persistedPick = persisted && typeof state.pick === "string" && optionKeys.includes(state.pick) ? state.pick : null;
  const persistedOther = persisted && typeof state.other_text === "string" ? state.other_text : "";
  let selected = persistedPick;
  let busy = false;
  let savedConfirmed = persisted && state.saved === true;

  const setStatus = (message, kind) => {
    status.textContent = message;
    status.dataset.state = kind || "idle";
  };
  const renderSelection = () => {
    optionEls.forEach((el) => {
      const on = selected !== null && el.getAttribute("data-key") === selected;
      el.dataset.sparSelected = on ? "true" : "false";
      el.setAttribute("aria-checked", on ? "true" : "false");
    });
  };
  const persistedMatches = () => persisted && selected === persistedPick && textarea.value.trim() === persistedOther;
  const updateForEdit = () => {
    if (busy) return;
    if (persistedMatches()) setStatus(savedConfirmed ? "Saved." : "Saved pick.", "saved");
    else if (selected) setStatus("Not saved yet.", "pending");
    else setStatus("", "idle");
  };
  const choose = (key) => {
    if (busy || !key || !optionKeys.includes(key)) return;
    selected = key;
    renderSelection();
    updateForEdit();
  };

  optionEls.forEach((el) => {
    el.setAttribute("role", "radio");
    el.setAttribute("aria-checked", "false");
    el.setAttribute("tabindex", "0");
    el.addEventListener("click", () => choose(el.getAttribute("data-key") || ""));
    el.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        choose(el.getAttribute("data-key") || "");
      }
    });
  });
  if (persisted) textarea.value = persistedOther;
  renderSelection();
  if (state.stale === true && !persisted) {
    setStatus("This question changed. Repick to save a current answer. Not saved yet.", "error");
  } else if (savedConfirmed) {
    setStatus("Saved.", "saved");
  } else if (persisted) {
    setStatus("Saved pick.", "saved");
  } else {
    setStatus("", "idle");
  }
  textarea.addEventListener("input", updateForEdit);

  button.addEventListener("click", async () => {
    if (busy) return;
    if (!selected) {
      setStatus("Pick one option first. Not saved.", "error");
      return;
    }
    const otherText = textarea.value.trim();
    if (selected === "other" && !otherText) {
      setStatus("Describe your other answer before saving. Not saved.", "error");
      textarea.focus();
      return;
    }
    busy = true;
    button.disabled = true;
    setStatus("Saving...", "pending");
    const body = new URLSearchParams();
    body.set("review_id", state.review_id);
    body.set("page_id", state.page_id);
    body.set("revision", state.revision);
    body.set("pick", selected);
    body.set("other_text", otherText);
    try {
      const response = await fetch("/opinions/" + encodeURIComponent(state.review_id), {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: body.toString(),
        redirect: "follow"
      });
      if (!response.ok) {
        if (response.status === 409) setStatus("This question changed. Reload and repick. Not saved.", "error");
        else if (response.status === 503) setStatus("Opinion storage unavailable. Not saved.", "error");
        else if (response.status === 403) setStatus("This page cannot save from here. Not saved.", "error");
        else setStatus("Not saved. Check your choice and try again.", "error");
        busy = false;
        button.disabled = false;
        return;
      }
      savedConfirmed = true;
      busy = false;
      button.disabled = false;
      setStatus("Saved.", "saved");
      window.location.assign(window.location.pathname + "?saved=" + encodeURIComponent(state.page_id));
    } catch (_error) {
      setStatus("Not saved. The board did not answer.", "error");
      busy = false;
      button.disabled = false;
    }
  });
})();
