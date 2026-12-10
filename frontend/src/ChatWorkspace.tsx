import type { Dispatch, SetStateAction, FormEvent, RefObject } from "react";
import type { Conversation } from "./types";
import ChatMessages from "./ChatMessages";

const stateLabels: Record<string, string> = {
  collecting_context: "Уточняем процесс",
  draft: "Черновик",
  needs_review: "Требует проверки",
  ready: "Автоматически проверено",
};
type Props = {
  conversation: Conversation | null;
  dirty: boolean;
  busy: boolean;
  sending: boolean;
  status: string;
  provider: string;
  userId: string;
  models: { id: string; label: string }[];
  selectedModel: string;
  setSelectedModel: (value: string) => void;
  rename: string | null;
  setRename: (value: string | null) => void;
  renameConversation: (event: FormEvent) => Promise<void>;
  versionsOpen: boolean;
  setVersionsOpen: Dispatch<SetStateAction<boolean>>;
  restore: (id: string) => Promise<void>;
  menuSource?: string;
  toggleMenu: (
    conversation: Conversation,
    source: string,
    element: HTMLElement,
  ) => void;
  chatEnd: RefObject<HTMLDivElement | null>;
  retryJob: (id: string) => void;
  send: (
    event?: FormEvent,
    answer?: { id: string; answer: string },
  ) => Promise<void>;
  content: string;
  setContent: (value: string) => void;
  file: RefObject<HTMLInputElement | null>;
  loadFile: (file?: File) => Promise<void>;
  cancelJob: () => void;
};
export default function ChatWorkspace({
  conversation,
  dirty,
  busy,
  sending,
  status,
  provider,
  userId,
  models,
  selectedModel,
  setSelectedModel,
  rename,
  setRename,
  renameConversation,
  versionsOpen,
  setVersionsOpen,
  restore,
  menuSource,
  toggleMenu,
  chatEnd,
  retryJob,
  send,
  content,
  setContent,
  file,
  loadFile,
  cancelJob,
}: Props) {
  const hasInput = !!content.trim();
  return (
    <section
      className={"chat-panel " + (!conversation ? "chat-landing" : "")}
      aria-label="Диалог о процессе"
    >
      <header className="conversation-header">
        <div className="conversation-heading">
          <h1
            onDoubleClick={() => {
              if (conversation && !busy) setRename(conversation.title);
            }}
            title={conversation ? "Двойной щелчок — переименовать" : undefined}
          >
            {conversation?.title || "Над каким процессом работаем сегодня?"}
          </h1>
          {conversation && (
            <small>
              {stateLabels[conversation.status]}
              {dirty ? " · сохраняем ручные правки" : ""}
            </small>
          )}
        </div>
        {conversation && (
          <div className="conversation-header-actions">
            <button
              className="text-button versions-toggle"
              disabled={busy}
              onClick={() => setVersionsOpen(!versionsOpen)}
              aria-expanded={versionsOpen}
            >
              Версии ({conversation.versions.length})
            </button>
            <button
              className="icon-button"
              data-chat-menu="true"
              aria-label="Действия диалога"
              aria-haspopup="menu"
              aria-expanded={menuSource === "header"}
              disabled={busy}
              onClick={(event) =>
                toggleMenu(conversation, "header", event.currentTarget)
              }
            >
              •••
            </button>
          </div>
        )}
      </header>
      {provider.startsWith("fixture:") && (
        <p className="provider-fixture" role="note">
          Демо fixture: текст не анализируется, схема фиксированная.
        </p>
      )}
      {models.length > 0 ? (
        <label className="model-picker">
          Модель
          <select
            aria-label="Модель"
            title="Модель для следующего сообщения"
            value={selectedModel}
            disabled={busy}
            onChange={(event) => {
              setSelectedModel(event.target.value);
              localStorage.setItem("bpmn.model." + userId, event.target.value);
            }}
          >
            {models.map((model) => (
              <option key={model.id} value={model.id}>
                {model.label}
              </option>
            ))}
          </select>
        </label>
      ) : (
        provider &&
        !provider.startsWith("fixture:") && (
          <small className="provider-label">
            Модель:{" "}
            {provider.includes("Qwen3.6-35B-A3B")
              ? "Qwen3.6 35B-A3B"
              : provider.replace(/^[^:]+:/, "").replace(/:[^:]+$/, "")}
          </small>
        )
      )}
      {rename !== null && (
        <form
          className="rename-form"
          onSubmit={(e) => void renameConversation(e)}
        >
          <input
            aria-label="Название диалога"
            required
            maxLength={120}
            value={rename}
            onChange={(e) => setRename(e.target.value)}
          />
          <button>Сохранить название</button>
          <button type="button" onClick={() => setRename(null)}>
            Отмена
          </button>
        </form>
      )}
      {versionsOpen && (
        <section className="version-list" aria-label="Версии диаграммы">
          {conversation?.versions.map((v) => (
            <div
              key={v.id}
              className={
                v.id === conversation.current_version_id
                  ? "current-version"
                  : ""
              }
            >
              <span>
                v{v.version_number} ·{" "}
                {v.source === "ai"
                  ? "Ассистент"
                  : v.source === "manual"
                    ? "Ручные правки"
                    : "Восстановлена"}
                {v.id === conversation.current_version_id ? " · открыта" : ""}
              </span>
              <button
                disabled={busy || v.id === conversation.current_version_id}
                onClick={() => void restore(v.id)}
              >
                Открыть v{v.version_number}
              </button>
            </div>
          ))}
        </section>
      )}
      <ChatMessages
        conversation={conversation}
        busy={busy}
        sending={sending}
        status={status}
        chatEnd={chatEnd}
        onRetry={retryJob}
        onAnswer={(answer) => send(undefined, answer)}
      />
      <form className="chat-composer" onSubmit={(e) => void send(e)}>
        <label className="sr-only" htmlFor="chat-message">
          Сообщение
        </label>
        <textarea
          id="chat-message"
          placeholder="Опишите процесс или предложите изменение…"
          value={content}
          maxLength={12000}
          disabled={busy}
          onChange={(e) => setContent(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              void send();
            }
          }}
        />
        <div className="composer-actions">
          <input
            hidden
            ref={file}
            type="file"
            accept=".bpmn,.xml"
            onChange={(e) => void loadFile(e.target.files?.[0])}
          />
          <button
            className="text-button"
            type="button"
            disabled={busy}
            onClick={() => file.current?.click()}
          >
            Импорт BPMN
          </button>
          <button disabled={busy || !hasInput}>Отправить</button>
        </div>
        <small className="composer-hint">
          Ctrl/⌘ + Enter — отправить · Enter — новая строка
        </small>
        {!sending && !conversation?.active_job_id && (
          <p role="status">{status}</p>
        )}
        {conversation?.active_job_id && (
          <button
            type="button"
            className="text-button"
            onClick={() => {
              cancelJob();
            }}
          >
            Отменить запрос
          </button>
        )}
      </form>
    </section>
  );
}
