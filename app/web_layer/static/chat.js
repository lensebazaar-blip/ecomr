const logEl = document.getElementById("chat-log");
const tabsEl = document.getElementById("chat-tabs");
const formEl = document.getElementById("chat-form");
const inputEl = document.getElementById("chat-input");
const newBtn = document.getElementById("new-chat");

const KEY = "ecomr.activeConversation";
let conversations = [];
let activeId = Number(sessionStorage.getItem(KEY) || 0);
let socket = null;

function bubble(role, content) {
  const div = document.createElement("div");
  div.className = `bubble ${role}`;
  div.textContent = content;
  return div;
}

function renderTabs() {
  tabsEl.innerHTML = "";
  conversations.forEach((c) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = c.title || `Chat ${c.id}`;
    if (c.id === activeId) btn.classList.add("active");
    btn.addEventListener("click", () => selectConversation(c.id));
    tabsEl.appendChild(btn);
  });
}

function renderLog() {
  const conv = conversations.find((c) => c.id === activeId);
  logEl.innerHTML = "";
  if (!conv) return;
  conv.messages.forEach((m) => logEl.appendChild(bubble(m.role, m.content)));
  logEl.scrollTop = logEl.scrollHeight;
}

function selectConversation(id) {
  activeId = id;
  sessionStorage.setItem(KEY, String(id));
  renderTabs();
  renderLog();
}

async function loadState() {
  const res = await fetch("/api/chat", { credentials: "same-origin" });
  const data = await res.json();
  conversations = data.conversations || [];
  if (!conversations.length) return;
  if (!conversations.some((c) => c.id === activeId)) {
    activeId = conversations[0].id;
  }
  sessionStorage.setItem(KEY, String(activeId));
  renderTabs();
  renderLog();
}

function connectWs() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${proto}://${location.host}/ws/chat`);
  socket.addEventListener("message", (event) => {
    const data = JSON.parse(event.data);
    if (data.error) return;
    const conv = conversations.find((c) => c.id === data.conversation_id);
    if (conv && data.assistant) {
      conv.messages.push(data.assistant);
      if (data.title) conv.title = data.title;
      if (conv.id === activeId) renderLog();
      renderTabs();
    }
  });
}

formEl.addEventListener("submit", async (event) => {
  event.preventDefault();
  const content = inputEl.value.trim();
  if (!content) return;
  inputEl.value = "";
  const conv = conversations.find((c) => c.id === activeId);
  if (conv) {
    conv.messages.push({ role: "user", content });
    renderLog();
  }
  const pending = document.createElement("div");
  pending.className = "bubble assistant";
  pending.textContent = "Thinking — keep shopping, this thread stays live…";
  logEl.appendChild(pending);

  try {
    const res = await fetch("/api/chat/send", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ conversation_id: activeId, content }),
    });
    const data = await res.json();
    pending.remove();
    if (data.conversation_id && data.assistant) {
      let target = conversations.find((c) => c.id === data.conversation_id);
      if (!target) {
        target = { id: data.conversation_id, title: content.slice(0, 48), messages: [data.user] };
        conversations.unshift(target);
        activeId = target.id;
      }
      const last = target.messages[target.messages.length - 1];
      if (!last || last.role !== "assistant" || last.content !== data.assistant.content) {
        target.messages.push(data.assistant);
      }
      renderTabs();
      renderLog();
    }
  } catch (err) {
    pending.textContent = "Could not reach the assistant. Try again.";
  }
});

newBtn.addEventListener("click", async () => {
  const res = await fetch("/api/chat/new", { method: "POST", credentials: "same-origin" });
  const conv = await res.json();
  conversations.unshift({ id: conv.id, title: conv.title, messages: [] });
  selectConversation(conv.id);
});

loadState();
connectWs();
