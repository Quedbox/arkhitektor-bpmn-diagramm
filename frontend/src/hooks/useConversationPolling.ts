import { useEffect, useRef } from "react";
import { api, errorText } from "../api";
import type { Conversation } from "../types";

export function useConversationPolling(
  conversation: Conversation | null,
  apply: (conversation: Conversation) => void,
  refreshHistory: () => Promise<void>,
  setStatus: (status: string) => void,
) {
  const callbacks = useRef({ apply, refreshHistory, setStatus });
  callbacks.current = { apply, refreshHistory, setStatus };
  const conversationId = conversation?.id;
  const jobId = conversation?.active_job_id;

  useEffect(() => {
    if (!conversationId || !jobId) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;

    async function poll() {
      try {
        const next = await api<Conversation>(
          "/conversations/" + conversationId,
        );
        if (cancelled) return;
        callbacks.current.apply(next);
        if (next.active_job_id) {
          const job = await api("/jobs/" + next.active_job_id);
          if (cancelled) return;
          callbacks.current.setStatus(
            job.stage === "layout"
              ? "Обновляем диаграмму…"
              : "Ассистент работает…",
          );
          timer = setTimeout(poll, 900);
        } else {
          callbacks.current.setStatus("");
          await callbacks.current.refreshHistory();
        }
      } catch (error) {
        if (!cancelled) {
          callbacks.current.setStatus(errorText(error));
          timer = setTimeout(poll, 3000);
        }
      }
    }

    void poll();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [conversationId, jobId]);
}
