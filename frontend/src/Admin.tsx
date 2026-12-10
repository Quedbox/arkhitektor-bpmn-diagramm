import { useState, useEffect, type FormEvent } from "react";
import { api, errorText } from "./api";
import type { User } from "./types";
export default function Admin({
  user,
  onClose,
}: {
  user: User;
  onClose: () => void;
}) {
  const [users, setUsers] = useState<User[]>([]),
    [username, setUsername] = useState(""),
    [password, setPassword] = useState(""),
    [role, setRole] = useState("user"),
    [status, setStatus] = useState("");
  const [resetId, setResetId] = useState<string | null>(null),
    [resetPassword, setResetPassword] = useState(""),
    [busy, setBusy] = useState(false);
  async function load() {
    setUsers(await api("/admin/users"));
  }
  useEffect(() => {
    void load().catch((e) => setStatus(errorText(e)));
  }, []);
  async function create(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      await api("/admin/users", "POST", { username, password, role });
      setUsername("");
      setPassword("");
      setStatus("Аккаунт создан.");
      await load();
    } catch (e) {
      setStatus(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  async function update(id: string, body: unknown) {
    setBusy(true);
    try {
      await api("/admin/users/" + id, "PATCH", body);
      setResetId(null);
      setResetPassword("");
      setStatus("Аккаунт обновлён; при сбросе пароля сессии отозваны.");
      await load();
    } catch (e) {
      setStatus(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="admin-screen">
      <header>
        <h1>Пользователи</h1>
        <button className="secondary" onClick={onClose}>
          К процессам
        </button>
      </header>
      <form className="admin-create" onSubmit={(e) => void create(e)}>
        <h2>Создать аккаунт</h2>
        <label>
          Логин
          <input
            required
            minLength={3}
            value={username}
            onChange={(e) => setUsername(e.target.value)}
          />
        </label>
        <label>
          Пароль
          <input
            required
            minLength={10}
            type="password"
            autoComplete="new-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        <label>
          Роль
          <select value={role} onChange={(e) => setRole(e.target.value)}>
            <option value="user">Пользователь</option>
            <option value="admin">Администратор</option>
          </select>
        </label>
        <button disabled={busy}>Создать</button>
      </form>
      <p role="status">{status}</p>
      <table>
        <thead>
          <tr>
            <th>Логин</th>
            <th>Роль</th>
            <th>Состояние</th>
            <th>Действия</th>
          </tr>
        </thead>
        <tbody>
          {users.map((u) => (
            <tr key={u.id}>
              <td>{u.username}</td>
              <td>{u.role}</td>
              <td>{u.is_active ? "Активен" : "Отключён"}</td>
              <td>
                <button disabled={busy} onClick={() => setResetId(u.id)}>
                  Сбросить пароль
                </button>{" "}
                <button
                  className="secondary"
                  disabled={busy || u.id === user.id}
                  onClick={() => void update(u.id, { is_active: !u.is_active })}
                >
                  {u.is_active ? "Отключить" : "Активировать"}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {resetId && (
        <form
          className="admin-reset"
          onSubmit={(e) => {
            e.preventDefault();
            void update(resetId, { password: resetPassword });
          }}
        >
          <label>
            Новый пароль
            <input
              required
              minLength={10}
              type="password"
              autoComplete="new-password"
              value={resetPassword}
              onChange={(e) => setResetPassword(e.target.value)}
            />
          </label>
          <button disabled={busy}>Сохранить пароль</button>
          <button
            type="button"
            className="secondary"
            onClick={() => setResetId(null)}
          >
            Отмена
          </button>
        </form>
      )}
    </main>
  );
}
