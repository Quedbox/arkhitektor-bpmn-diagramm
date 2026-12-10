import { useState, useEffect, type FormEvent } from "react";
import { api, errorText } from "./api";
import type { User } from "./types";
export default function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [username, setUsername] = useState(""),
    [password, setPassword] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      onLogin(await api("/auth/login", "POST", { username, password }));
      setPassword("");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="login-screen">
      <form className="login-card" onSubmit={(e) => void submit(e)}>
        <div className="brand-mark">B</div>
        <h1>Архитектор BPMN</h1>
        <p>Войдите, чтобы продолжить работу над процессами.</p>
        <label>
          Логин
          <input
            autoComplete="username"
            required
            value={username}
            onChange={(e) => setUsername(e.target.value)}
          />
        </label>
        <label>
          Пароль
          <input
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        <button disabled={busy}>Войти</button>
        <p role="alert">{error}</p>
        <small>Аккаунты создаёт администратор.</small>
      </form>
    </main>
  );
}
