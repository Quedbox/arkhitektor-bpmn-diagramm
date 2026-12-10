import type { Conversation, User } from "./types";
type Props = {
  history: Conversation[];
  currentId?: string;
  menuSource?: string;
  user: User;
  busy: boolean;
  disabled: boolean;
  open: (id: string | null) => Promise<void>;
  beginRename: (conversation: Conversation) => Promise<void>;
  toggleMenu: (
    conversation: Conversation,
    source: string,
    element: HTMLElement,
  ) => void;
  openAdmin: () => Promise<void>;
  logout: () => Promise<void>;
};
export default function HistoryPanel({
  history,
  currentId,
  menuSource,
  user,
  busy,
  disabled,
  open,
  beginRename,
  toggleMenu,
  openAdmin,
  logout,
}: Props) {
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const day = today.getTime() / 1000;
  return (
    <aside
      id="process-history"
      className="history-sidebar"
      aria-label="Панель истории"
    >
      <div className="sidebar-heading">
        <a
          className="brand"
          href="/"
          onClick={(e) => {
            e.preventDefault();
            void open(null);
          }}
        >
          Архитектор BPMN
        </a>
      </div>
      <button
        className="new-process"
        disabled={disabled}
        onClick={() => void open(null)}
      >
        + Новый процесс
      </button>
      <nav aria-label="История процессов">
        {["Сегодня", "Вчера", "Ранее"].map((group, index) => {
          const items = history.filter((c) =>
            index === 0
              ? c.updated_at >= day
              : index === 1
                ? c.updated_at >= day - 86400 && c.updated_at < day
                : c.updated_at < day - 86400,
          );
          return (
            items.length > 0 && (
              <div key={group}>
                <h2>{group}</h2>
                {items.map((c) => (
                  <div
                    key={c.id}
                    className={
                      "history-row" + (c.id === currentId ? " selected" : "")
                    }
                  >
                    <button
                      className="history-item"
                      disabled={disabled}
                      onClick={() => void open(c.id)}
                      onDoubleClick={() => void beginRename(c)}
                      title="Двойной щелчок — переименовать"
                    >
                      {c.title}
                      {c.active_job_id && <span> · · ·</span>}
                    </button>
                    <button
                      className="history-menu-trigger icon-button"
                      data-chat-menu="true"
                      aria-label={"Действия чата «" + c.title + "»"}
                      aria-haspopup="menu"
                      aria-expanded={menuSource === c.id}
                      disabled={disabled}
                      onClick={(event) =>
                        toggleMenu(c, c.id, event.currentTarget)
                      }
                    >
                      •••
                    </button>
                  </div>
                ))}
              </div>
            )
          );
        })}
      </nav>
      <div className="account">
        <span>{user.username}</span>
        {user.role === "admin" && (
          <button
            className="text-button"
            disabled={busy}
            onClick={() => void openAdmin()}
          >
            Пользователи
          </button>
        )}
        <button
          className="text-button"
          disabled={busy}
          onClick={() => void logout()}
        >
          Выйти
        </button>
      </div>
    </aside>
  );
}
