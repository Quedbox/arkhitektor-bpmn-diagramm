import {
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import DiagramEditor, { type EditorHandle } from "./DiagramEditor";
import Login from "./Login";
import Admin from "./Admin";
import HistoryPanel from "./HistoryPanel";
import ChatWorkspace from "./ChatWorkspace";
import { api, request, errorText } from "./api";
import type { User, Conversation } from "./types";
import { useConversationPolling } from "./hooks/useConversationPolling";
import { useEditorAutosave } from "./hooks/useEditorAutosave";
const clamp = (value: number, min: number, max: number) =>
  Math.min(Math.max(value, min), max);
function preference(key: string, fallback: number) {
  const value = Number(localStorage.getItem(key));
  return Number.isFinite(value) && value > 0 ? value : fallback;
}
function SidebarIcon() {
  return (
    <svg
      width="19"
      height="19"
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      aria-hidden="true"
    >
      <rect x="2.5" y="3" width="15" height="14" rx="2" />
      <path d="M8 3v14" />
    </svg>
  );
}
function ResizeHandle({
  label,
  value,
  min,
  max,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  onChange: (value: number) => void;
}) {
  const drag = useRef<{
    x: number;
    value: number;
  } | null>(null);
  function finish() {
    drag.current = null;
    document.body.classList.remove("resizing-panels");
  }
  useEffect(
    () => () => {
      document.body.classList.remove("resizing-panels");
    },
    [],
  );
  return (
    <div
      className="panel-resizer"
      role="separator"
      aria-label={label}
      aria-orientation="vertical"
      aria-valuemin={min}
      aria-valuemax={max}
      aria-valuenow={Math.round(value)}
      tabIndex={0}
      onPointerDown={(event) => {
        if (event.button !== 0) return;
        event.preventDefault();
        drag.current = { x: event.clientX, value };
        event.currentTarget.setPointerCapture(event.pointerId);
        document.body.classList.add("resizing-panels");
      }}
      onPointerMove={(event) => {
        if (drag.current)
          onChange(
            clamp(
              drag.current.value + event.clientX - drag.current.x,
              min,
              max,
            ),
          );
      }}
      onPointerUp={finish}
      onPointerCancel={finish}
      onLostPointerCapture={finish}
      onKeyDown={(event) => {
        const next =
          event.key === "ArrowLeft"
            ? value - 16
            : event.key === "ArrowRight"
              ? value + 16
              : event.key === "Home"
                ? min
                : event.key === "End"
                  ? max
                  : null;
        if (next !== null) {
          event.preventDefault();
          onChange(clamp(next, min, max));
        }
      }}
    />
  );
}
export default function ProductApp() {
  const [user, setUser] = useState<User | null>(null),
    [loading, setLoading] = useState(true),
    [admin, setAdmin] = useState(location.pathname === "/admin");
  const [history, setHistory] = useState<Conversation[]>([]),
    [conversation, setConversation] = useState<Conversation | null>(null);
  const current = useRef<Conversation | null>(null);
  const editor = useRef<EditorHandle>(null);
  const [content, setContent] = useState(""),
    [status, setStatus] = useState(""),
    [sending, setSending] = useState(false);
  const { saving, dirty, saveEditor, markDirty } = useEditorAutosave(
    current,
    editor,
    apply,
    setStatus,
  );
  const [versionsOpen, setVersionsOpen] = useState(false),
    [rename, setRename] = useState<string | null>(null),
    [provider, setProvider] = useState("");
  const [models, setModels] = useState<
      {
        id: string;
        label: string;
      }[]
    >([]),
    [selectedModel, setSelectedModel] = useState("");
  const [sidebarOpen, setSidebarOpen] = useState(
    () =>
      localStorage.getItem("bpmn.sidebar.open") !== "false" &&
      window.innerWidth > 850,
  );
  const [sidebarWidth, setSidebarWidth] = useState(() =>
    clamp(preference("bpmn.sidebar.width", 230), 180, 380),
  );
  const [chatWidth, setChatWidth] = useState(() =>
    clamp(
      preference("bpmn.chat.width", window.innerWidth * 0.31),
      280,
      Math.max(280, window.innerWidth - 560),
    ),
  );
  const [viewportWidth, setViewportWidth] = useState(window.innerWidth);
  const [menu, setMenu] = useState<{
    conversation: Conversation;
    x: number;
    y: number;
    source: string;
  } | null>(null);
  const menuRef = useRef<HTMLDivElement>(null),
    menuTrigger = useRef<HTMLElement | null>(null),
    sidebarToggle = useRef<HTMLButtonElement>(null);
  const file = useRef<HTMLInputElement>(null),
    chatEnd = useRef<HTMLDivElement>(null);
  const busy = sending || saving || !!conversation?.active_job_id;
  const hasInput = !!content.trim();
  async function refreshHistory() {
    setHistory(await api("/conversations"));
  }
  function apply(c: Conversation) {
    current.current = c;
    setConversation(c);
    sessionStorage.setItem("bpmn.conversation." + user!.id, c.id);
  }
  useEffect(() => {
    void api("/auth/me")
      .then(setUser)
      .catch(() => {})
      .finally(() => setLoading(false));
  }, []);
  useEffect(() => {
    if (!user) return;
    let cancelled = false;
    void refreshHistory().catch((e) => setStatus(errorText(e)));
    void fetch("/api/health")
      .then((r) => r.json())
      .then((x) => {
        if (cancelled) return;
        setProvider(x.provider || "");
        const options = x.model_options || [];
        setModels(options);
        const stored = localStorage.getItem("bpmn.model." + user.id);
        setSelectedModel(
          options.some((m: { id: string }) => m.id === stored)
            ? stored
            : x.default_model || options[0]?.id || "",
        );
      })
      .catch(() => {});
    const id = sessionStorage.getItem("bpmn.conversation." + user.id);
    if (id)
      void api("/conversations/" + id)
        .then((c) => {
          if (!cancelled) apply(c);
        })
        .catch(() => sessionStorage.removeItem("bpmn.conversation." + user.id));
    return () => {
      cancelled = true;
    };
  }, [user?.id]);
  useEffect(() => {
    chatEnd.current?.scrollIntoView({ block: "end" });
  }, [conversation?.messages.length, viewportWidth]);
  useEffect(() => {
    localStorage.setItem("bpmn.sidebar.open", String(sidebarOpen));
  }, [sidebarOpen]);
  useEffect(() => {
    localStorage.setItem("bpmn.sidebar.width", String(sidebarWidth));
  }, [sidebarWidth]);
  useEffect(() => {
    localStorage.setItem("bpmn.chat.width", String(chatWidth));
  }, [chatWidth]);
  useEffect(() => {
    const resize = () => setViewportWidth(window.innerWidth);
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, []);
  useEffect(() => {
    if (!menu) return;
    menuRef.current
      ?.querySelector<HTMLButtonElement>("button:not(:disabled)")
      ?.focus();
    const close = (event: PointerEvent) => {
      if (
        !menuRef.current?.contains(event.target as Node) &&
        !(event.target as Element).closest?.("[data-chat-menu]")
      )
        setMenu(null);
    };
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setMenu(null);
        menuTrigger.current?.focus();
      }
    };
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", key);
    };
  }, [menu]);
  useEffect(() => {
    if (rename !== null)
      document.querySelector<HTMLInputElement>(".rename-form input")?.focus();
  }, [rename]);
  useConversationPolling(conversation, apply, refreshHistory, setStatus);
  function cancelJob() {
    if (!conversation?.active_job_id) return;
    void api("/jobs/" + conversation.active_job_id, "DELETE")
      .then(() => api<Conversation>("/conversations/" + conversation.id))
      .then(apply)
      .catch((error) => setStatus(errorText(error)));
  }
  function retryJob(jobId: string) {
    void api("/jobs/" + jobId + "/retry", "POST")
      .then(() => api<Conversation>("/conversations/" + conversation!.id))
      .then(apply)
      .catch((error) => setStatus(errorText(error)));
  }
  async function open(id: string | null) {
    try {
      await saveEditor();
      if (id) apply(await api("/conversations/" + id));
      else {
        setConversation(null);
        current.current = null;
        sessionStorage.removeItem("bpmn.conversation." + user!.id);
      }
      setContent("");
      setStatus("");
      setVersionsOpen(false);
      setRename(null);
      setMenu(null);
      if (viewportWidth <= 850) setSidebarOpen(false);
    } catch (e) {
      setStatus(errorText(e));
    }
  }
  async function send(
    e?: FormEvent,
    questionAnswer?: {
      id: string;
      answer: string;
    },
  ) {
    e?.preventDefault();
    if ((!hasInput && !questionAnswer) || busy) return;
    setSending(true);
    setStatus("Отправляем сообщение…");
    try {
      let c = await saveEditor();
      if (!c) c = await api("/conversations", "POST");
      const selected = editor.current
        ? (await editor.current.save()).selected_element_id
        : undefined;
      await api("/conversations/" + c!.id + "/turns", "POST", {
        content: questionAnswer ? "" : content,
        base_version_id: c!.current_version_id,
        selected_element_id: selected,
        answers: questionAnswer
          ? { [questionAnswer.id]: questionAnswer.answer }
          : {},
        model: models.length ? selectedModel : undefined,
      });
      apply(await api("/conversations/" + c!.id));
      if (!questionAnswer) setContent("");
      await refreshHistory();
    } catch (e) {
      setStatus(errorText(e));
    } finally {
      setSending(false);
    }
  }
  async function review() {
    setSending(true);
    try {
      const c = await saveEditor();
      await api("/conversations/" + c!.id + "/review", "POST", {
        base_version_id: c!.current_version_id,
        model: models.length ? selectedModel : undefined,
      });
      apply(await api("/conversations/" + c!.id));
    } catch (e) {
      setStatus(errorText(e));
    } finally {
      setSending(false);
    }
  }
  async function restore(vid: string) {
    setSending(true);
    try {
      const c = await saveEditor();
      apply(
        await api(
          "/conversations/" + c!.id + "/versions/" + vid + "/restore",
          "POST",
          { base_version_id: c!.current_version_id },
        ),
      );
      setVersionsOpen(false);
    } catch (e) {
      setStatus(errorText(e));
    } finally {
      setSending(false);
    }
  }
  async function loadFile(selected?: File) {
    if (!selected) return;
    setSending(true);
    try {
      let c = await saveEditor();
      if (!c) c = await api("/conversations", "POST");
      const data = new FormData();
      data.append("file", selected);
      const result = await request("/v1/bpmn/import", {
        method: "POST",
        body: data,
      });
      apply(
        await api("/conversations/" + c!.id + "/editor", "POST", {
          bpmn: result.bpmn,
          base_version_id: c!.current_version_id,
          file_name: selected.name,
        }),
      );
      await refreshHistory();
      setStatus("Файл импортирован.");
    } catch (e) {
      setStatus(errorText(e));
    } finally {
      setSending(false);
      if (file.current) file.current.value = "";
    }
  }
  async function logout() {
    try {
      await saveEditor();
      await api("/auth/logout", "POST");
      setUser(null);
      setConversation(null);
      current.current = null;
      setHistory([]);
      setAdmin(false);
      window.history.replaceState({}, "", "/");
    } catch (e) {
      setStatus(errorText(e));
    }
  }
  async function openAdmin() {
    try {
      await saveEditor();
      setAdmin(true);
      window.history.replaceState({}, "", "/admin");
    } catch (e) {
      setStatus(errorText(e));
    }
  }
  async function remove(c: Conversation) {
    setMenu(null);
    if (!window.confirm("Удалить диалог «" + c.title + "» и его версии?"))
      return;
    try {
      await saveEditor();
      await api("/conversations/" + c.id, "DELETE");
      if (current.current?.id === c.id) {
        setConversation(null);
        current.current = null;
        sessionStorage.removeItem("bpmn.conversation." + user!.id);
      }
      await refreshHistory();
    } catch (e) {
      setStatus(errorText(e));
    }
  }
  async function renameConversation(e: FormEvent) {
    e.preventDefault();
    try {
      await api("/conversations/" + conversation!.id, "PATCH", {
        title: rename,
      });
      apply(await api("/conversations/" + conversation!.id));
      setRename(null);
      await refreshHistory();
    } catch (e) {
      setStatus(errorText(e));
    }
  }
  async function beginRename(c: Conversation) {
    if (saving || sending) return;
    await open(c.id);
    if (current.current?.id === c.id) setRename(current.current.title);
  }
  async function downloadConversation(c: Conversation) {
    setMenu(null);
    try {
      await saveEditor();
      const detail = await api("/conversations/" + c.id);
      const url = URL.createObjectURL(
        new Blob([JSON.stringify(detail, null, 2)], {
          type: "application/json",
        }),
      );
      const link = document.createElement("a");
      link.href = url;
      link.download =
        (c.title.replace(/[\\/:*?"<>|]/g, " ").trim() || "Диалог") + ".json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setStatus(errorText(e));
    }
  }
  function toggleMenu(c: Conversation, source: string, element: HTMLElement) {
    if (menu?.source === source) {
      setMenu(null);
      return;
    }
    menuTrigger.current = element;
    const rect = element.getBoundingClientRect();
    setMenu({
      conversation: c,
      source,
      x: Math.max(8, Math.min(rect.right - 190, window.innerWidth - 202)),
      y: Math.max(8, Math.min(rect.bottom + 4, window.innerHeight - 145)),
    });
  }
  function menuKey(event: ReactKeyboardEvent<HTMLDivElement>) {
    const items = Array.from(
      event.currentTarget.querySelectorAll<HTMLButtonElement>(
        "button:not(:disabled)",
      ),
    );
    const index = items.indexOf(document.activeElement as HTMLButtonElement);
    const next =
      event.key === "ArrowDown"
        ? (index + 1) % items.length
        : event.key === "ArrowUp"
          ? (index - 1 + items.length) % items.length
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? items.length - 1
              : null;
    if (next !== null) {
      event.preventDefault();
      items[next]?.focus();
    } else if (event.key === "Tab") setMenu(null);
  }
  function closeSidebar() {
    setSidebarOpen(false);
    sidebarToggle.current?.focus();
  }
  if (loading)
    return (
      <main className="login-screen">
        <p>Подключаемся…</p>
      </main>
    );
  if (!user)
    return (
      <Login
        onLogin={(u) => {
          setUser(u);
          setStatus("");
        }}
      />
    );
  if (admin)
    return user.role === "admin" ? (
      <Admin
        user={user}
        onClose={() => {
          setAdmin(false);
          window.history.replaceState({}, "", "/");
        }}
      />
    ) : (
      <main>
        <p role="alert">Доступ только для администратора.</p>
        <button
          onClick={() => {
            setAdmin(false);
            window.history.replaceState({}, "", "/");
          }}
        >
          К процессам
        </button>
      </main>
    );
  const maxSidebarWidth =
    conversation?.current_version && viewportWidth > 850
      ? clamp(viewportWidth - 612, 180, 380)
      : 380;
  const visibleSidebarWidth = clamp(sidebarWidth, 180, maxSidebarWidth);
  const maxChatWidth = Math.max(
    280,
    viewportWidth - (sidebarOpen ? visibleSidebarWidth + 6 : 0) - 326,
  );
  const panelStyle = {
    "--sidebar-width": visibleSidebarWidth + "px",
    "--chat-width": clamp(chatWidth, 280, maxChatWidth) + "px",
  } as CSSProperties;
  return (
    <main
      style={panelStyle}
      className={
        "product-shell" +
        (conversation?.current_version ? " has-diagram" : "") +
        (sidebarOpen ? " sidebar-open" : " sidebar-closed")
      }
    >
      <button
        ref={sidebarToggle}
        className="icon-button sidebar-toggle"
        aria-label={sidebarOpen ? "Закрыть историю" : "Открыть историю"}
        title={sidebarOpen ? "Закрыть историю" : "Открыть историю"}
        aria-controls="process-history"
        aria-expanded={sidebarOpen}
        onClick={() => setSidebarOpen((open) => !open)}
      >
        <SidebarIcon />
      </button>
      {sidebarOpen && (
        <>
          <button
            className="sidebar-backdrop"
            aria-label="Закрыть панель истории"
            onClick={closeSidebar}
          />
          <HistoryPanel
            history={history}
            currentId={conversation?.id}
            menuSource={menu?.source}
            user={user}
            busy={busy}
            disabled={saving || sending}
            open={open}
            beginRename={beginRename}
            toggleMenu={toggleMenu}
            openAdmin={openAdmin}
            logout={logout}
          />
          <ResizeHandle
            label="Ширина истории"
            value={visibleSidebarWidth}
            min={180}
            max={maxSidebarWidth}
            onChange={setSidebarWidth}
          />
        </>
      )}
      <ChatWorkspace
        conversation={conversation}
        dirty={dirty}
        busy={busy}
        sending={sending}
        status={status}
        provider={provider}
        userId={user.id}
        models={models}
        selectedModel={selectedModel}
        setSelectedModel={setSelectedModel}
        rename={rename}
        setRename={setRename}
        renameConversation={renameConversation}
        versionsOpen={versionsOpen}
        setVersionsOpen={setVersionsOpen}
        restore={restore}
        menuSource={menu?.source}
        toggleMenu={toggleMenu}
        chatEnd={chatEnd}
        retryJob={retryJob}
        send={send}
        content={content}
        setContent={setContent}
        file={file}
        loadFile={loadFile}
        cancelJob={cancelJob}
      />

      {conversation?.current_version && (
        <>
          <ResizeHandle
            label="Ширина чата и диаграммы"
            value={clamp(chatWidth, 280, maxChatWidth)}
            min={280}
            max={maxChatWidth}
            onChange={setChatWidth}
          />
          <DiagramEditor
            key={conversation.id}
            ref={editor}
            snapshot={{ ...conversation.current_version, status: "completed" }}
            busy={busy}
            onDirty={markDirty}
            onReview={() => void review()}
          />
        </>
      )}
      {menu && (
        <div
          ref={menuRef}
          className="conversation-actions-menu"
          role="menu"
          aria-label="Действия чата"
          onKeyDown={menuKey}
          style={{ left: menu.x, top: menu.y }}
        >
          <button
            role="menuitem"
            disabled={busy}
            onClick={() => void beginRename(menu.conversation)}
          >
            Переименовать
          </button>
          <button
            role="menuitem"
            disabled={busy}
            onClick={() => void downloadConversation(menu.conversation)}
          >
            Скачать диалог
          </button>
          <button
            role="menuitem"
            className="delete-action"
            disabled={busy}
            onClick={() => void remove(menu.conversation)}
          >
            Удалить
          </button>
        </div>
      )}
    </main>
  );
}
