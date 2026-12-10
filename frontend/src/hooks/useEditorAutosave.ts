import { useEffect, useRef, useState, type RefObject } from "react";
import { api, errorText } from "../api";
import type { Conversation } from "../types";
import type { EditorHandle } from "../DiagramEditor";

/** All exits and AI requests await this same save operation. */
export function useEditorAutosave(
  current: RefObject<Conversation | null>,
  editor: RefObject<EditorHandle | null>,
  apply: (conversation: Conversation) => void,
  setStatus: (status: string) => void,
) {
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const dirtyRef = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const inFlight = useRef<Promise<Conversation | null> | null>(null);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  async function persist(conversation: Conversation): Promise<Conversation> {
    setSaving(true);
    try {
      const state = await editor.current!.save();
      const next = await api<Conversation>(
        "/conversations/" + conversation.id + "/editor",
        "POST",
        {
          bpmn: state.bpmn,
          base_version_id: conversation.current_version_id,
        },
      );
      apply(next);
      dirtyRef.current = false;
      setDirty(false);
      setStatus("Ручные изменения сохранены.");
      return next;
    } finally {
      setSaving(false);
    }
  }

  async function saveEditor(): Promise<Conversation | null> {
    if (timer.current) clearTimeout(timer.current);
    if (inFlight.current) return inFlight.current;
    if (
      !dirtyRef.current ||
      !current.current?.current_version ||
      !editor.current
    )
      return current.current;
    inFlight.current = persist(current.current);
    try {
      return await inFlight.current;
    } finally {
      inFlight.current = null;
    }
  }

  function markDirty() {
    dirtyRef.current = true;
    setDirty(true);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      void saveEditor().catch((error) =>
        setStatus("Изменения ещё не сохранены. " + errorText(error)),
      );
    }, 1500);
  }

  return { saving, dirty, saveEditor, markDirty };
}
