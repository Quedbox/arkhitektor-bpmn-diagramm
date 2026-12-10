import { request as api, ApiError } from "./api";
import {
  useEffect,
  useRef,
  useState,
  useImperativeHandle,
  forwardRef,
  type FormEvent,
} from "react";
import Modeler from "bpmn-js/lib/Modeler";
import { fitTaskLabels } from "./fitTaskLabels";
import {
  exportBaseName,
  exportFileName,
  type ExportFormat,
} from "./exportFilename";

type Issue = {
  code: string;
  message: string;
  severity: string;
  element_ids: string[];
};
type Validation = { valid: boolean; level: string; issues: Issue[] };
type Question = {
  id: string;
  question: string;
  options: string[];
  reason?: string;
  related_evidence?: string;
};
type SemanticIssue = {
  kind: string;
  explanation: string;
  quote?: string;
  requirement_ids: string[];
  node_ids: string[];
  element_ids: string[];
  anchor_is_context?: boolean;
  confirmation?: "confirmed" | "unconfirmed";
};
type Result = {
  status: string;
  bpmn?: string;
  xml?: string;
  file_name?: string;
  questions?: Question[];
  diagnostics?: string[];
  validation?: Validation;
  timings?: Record<string, unknown>;
  fixture?: boolean;
  request_id?: string;
  failure_stage?: string;
  review_status?: string;
  draft_reason?: string;
  draft_message?: string;
  retryable?: boolean;
  semantic_issues?: SemanticIssue[];
};
const semanticIssueLabels: Record<string, string> = {
  missing_action: "Действие или исход не покрыты планом",
  unsupported_action: "Действие не связано с требованием",
  wrong_actor: "Исполнитель не совпадает",
  wrong_order: "Порядок действий не подтверждён",
  wrong_branch: "Ветвление требует проверки",
  wrong_parallelism: "Параллельность требует проверки",
  wrong_loop: "Цикл требует проверки",
  missing_evidence: "Не подтверждена связь с исходным текстом",
  weak_task_label: "Уточните название действия",
  duplicate_trigger: "Возможное повторение стартового действия",
  incomplete_process: "Продолжение ещё не описано",
};
type StructuralState = "unknown" | "checking" | "valid" | "invalid";
type SaveHandle = {
  createWritable: () => Promise<{
    write: (data: Blob) => Promise<void>;
    close: () => Promise<void>;
    abort: () => Promise<void>;
  }>;
};
type SavePicker = (options: {
  suggestedName: string;
  excludeAcceptAllOption: boolean;
  types: { description: string; accept: Record<string, string[]> }[];
}) => Promise<SaveHandle>;

const jsonHeaders = { "Content-Type": "application/json" };

export type EditorHandle = {
  save: () => Promise<{ bpmn: string; selected_element_id?: string }>;
};
type Props = {
  snapshot: Result & { id: string };
  busy: boolean;
  onDirty: () => void;
  onReview: () => void;
};
export default forwardRef<EditorHandle, Props>(function DiagramEditor(
  { snapshot, busy, onDirty, onReview },
  ref,
) {
  const canvas = useRef<HTMLDivElement>(null);
  const modeler = useRef<Modeler | null>(null);
  const marked = useRef<string[]>([]);
  const selectedWarning = useRef<string | null>(null);
  const revision = useRef(0);
  const hasDiagram = useRef(false);
  const importing = useRef(false);
  const importedName = useRef<string | null>(null);
  const importPromise = useRef<Promise<void>>(Promise.resolve());
  const loadedVersion = useRef<string | null>(null);
  const requestedVersion = useRef(snapshot.id);
  requestedVersion.current = snapshot.id;
  const validateRef = useRef<() => Promise<void>>(async () => {});
  const dirtyRef = useRef(onDirty);
  dirtyRef.current = onDirty;
  const [status, setStatus] = useState("");
  const [ready, setReady] = useState(false);
  const [issues, setIssues] = useState<Issue[]>([]);
  const [details, setDetails] = useState<Result | null>(snapshot);
  const [semanticStale, setSemanticStale] = useState(false);
  const [structuralState, setStructuralState] =
    useState<StructuralState>("unknown");
  const [scale, setScale] = useState(1);
  const exportDialog = useRef<HTMLDialogElement>(null);
  const exportNameInput = useRef<HTMLInputElement>(null);
  const [exportRequest, setExportRequest] = useState<{
    format: ExportFormat;
    name: string;
  } | null>(null);
  const [exportBusy, setBusy] = useState(false);
  useImperativeHandle(
    ref,
    () => ({
      save: async () => {
        await importPromise.current;
        if (loadedVersion.current !== requestedVersion.current)
          throw new Error("Дождитесь загрузки выбранной версии диаграммы.");
        const xml = (await modeler.current!.saveXML({ format: true })).xml!;
        const selection = modeler.current!.get("selection") as {
          get: () => { id: string }[];
        };
        return { bpmn: xml, selected_element_id: selection.get()[0]?.id };
      },
    }),
    [],
  );
  useEffect(() => {
    if (!canvas.current) return;
    const editor = new Modeler({ container: canvas.current });
    modeler.current = editor;
    const resizeObserver = new ResizeObserver(() => {
      if (editor === modeler.current)
        (editor.get("canvas") as { resized: () => void }).resized();
    });
    resizeObserver.observe(canvas.current);
    hasDiagram.current = false;
    importing.current = false;
    marked.current = [];
    const eventBus = editor.get("eventBus") as {
      on: (event: string, fn: () => void) => void;
    };
    let debounce: ReturnType<typeof setTimeout>;
    let fitFrame = 0;
    eventBus.on("commandStack.changed", () => {
      if (importing.current) return;
      revision.current++;
      setIssues([]);
      clearTimeout(debounce);
      dirtyRef.current();
      setStructuralState("checking");
      setSemanticStale(true);
      cancelAnimationFrame(fitFrame);
      fitFrame = requestAnimationFrame(() => fitTaskLabels(editor));
      debounce = setTimeout(() => {
        void validateRef.current().catch(() => {});
      }, 700);
    });
    return () => {
      resizeObserver.disconnect();
      clearTimeout(debounce);
      cancelAnimationFrame(fitFrame);
      revision.current++;
      editor.destroy();
      modeler.current = null;
    };
  }, []);

  useEffect(() => {
    const dialog = exportDialog.current;
    if (!dialog) return;
    if (exportRequest && !dialog.open) {
      dialog.showModal();
      exportNameInput.current?.focus();
      exportNameInput.current?.select();
    } else if (!exportRequest && dialog.open) dialog.close();
  }, [exportRequest]);

  useEffect(() => {
    let cancelled = false;
    const pending = importPromise.current
      .catch(() => {})
      .then(async () => {
        if (cancelled) return;
        await importXml(snapshot.bpmn || snapshot.xml || "");
        if (cancelled) return;
        loadedVersion.current = snapshot.id;
        setDetails({ ...snapshot, status: "completed" });
        setSemanticStale(false);
        setStructuralState(snapshot.validation?.valid ? "valid" : "unknown");
        setIssues(snapshot.validation?.issues || []);
        setStatus("");
      });
    importPromise.current = pending;
    void pending.catch((e) => {
      if (!cancelled) setStatus(String(e));
    });
    return () => {
      cancelled = true;
    };
  }, [snapshot.id]);
  useEffect(() => {
    setDetails({ ...snapshot, status: "completed" });
  }, [snapshot]);
  async function importXml(xml: string) {
    const editor = modeler.current!;
    const selection = editor.get("selection") as {
      get: () => { id: string }[];
      select: (elements: any[]) => void;
    };
    const selectedIds = selection.get().map((e) => e.id);
    let old: string | undefined;
    if (hasDiagram.current) old = (await editor.saveXML({ format: true })).xml;
    importing.current = true;
    try {
      const { warnings } = await editor.importXML(xml);
      if (editor !== modeler.current) return;
      if (warnings.length)
        throw new Error("Редактор обнаружил неподдерживаемые элементы.");
      await document.fonts.ready;
      if (editor !== modeler.current) return;
      fitTaskLabels(editor);
      selectedWarning.current = null;
      fitCanvas(editor);
      const registry = editor.get("elementRegistry") as {
        get: (id: string) => any;
      };
      selection.select(
        selectedIds.map((id) => registry.get(id)).filter(Boolean),
      );
      revision.current++;
      hasDiagram.current = true;
      setReady(true);
      setIssues([]);
    } catch (error) {
      if (old && editor === modeler.current) await editor.importXML(old);
      throw error;
    } finally {
      if (editor === modeler.current) importing.current = false;
    }
  }
  async function validate() {
    const version = revision.current;
    const { xml } = await modeler.current!.saveXML({ format: true });
    const report: Validation = await api("/v1/bpmn/validate", {
      method: "POST",
      headers: jsonHeaders,
      body: JSON.stringify({ bpmn: xml }),
    });
    if (version !== revision.current) return;
    setIssues(report.issues);
    setStructuralState(report.valid ? "valid" : "invalid");
    const diagramCanvas = modeler.current!.get("canvas") as {
      addMarker: (id: string, cls: string) => void;
      removeMarker: (id: string, cls: string) => void;
    };
    for (const id of marked.current) {
      try {
        diagramCanvas.removeMarker(id, "validation-error");
      } catch {
        /* element was deleted */
      }
    }
    marked.current = report.issues
      .filter((x) => x.severity === "error")
      .flatMap((x) => x.element_ids);
    for (const id of marked.current) {
      try {
        diagramCanvas.addMarker(id, "validation-error");
      } catch {
        /* absent reference */
      }
    }
    setStatus(
      report.valid
        ? "Структура проверена"
        : "Исправьте отмеченные структурные ошибки.",
    );
  }
  function elementLabel(id: string): string {
    const registry = modeler.current?.get("elementRegistry") as
      | { get: (id: string) => any }
      | undefined;
    const element = registry?.get(id);
    if (!element) return id;
    if (element.type === "bpmn:SequenceFlow") {
      const from =
        element.source?.businessObject?.name || element.source?.id || "начало";
      const to =
        element.target?.businessObject?.name || element.target?.id || "конец";
      return `Связь: ${from} → ${to}`;
    }
    return `Блок: ${element.businessObject?.name || element.id}`;
  }
  function focusElement(id: string) {
    const editor = modeler.current;
    if (!editor) return;
    const registry = editor.get("elementRegistry") as {
      get: (id: string) => any;
    };
    const element = registry.get(id);
    if (!element) {
      setStatus(`Элемент ${id} был удалён из схемы.`);
      return;
    }
    const diagramCanvas = editor.get("canvas") as {
      addMarker: (id: string, cls: string) => void;
      removeMarker: (id: string, cls: string) => void;
      scrollToElement: (element: any, padding: number) => void;
    };
    if (selectedWarning.current) {
      try {
        diagramCanvas.removeMarker(selectedWarning.current, "semantic-warning");
      } catch {
        /* the previous element may have been deleted */
      }
    }
    diagramCanvas.addMarker(id, "semantic-warning");
    selectedWarning.current = id;
    diagramCanvas.scrollToElement(element, 90);
    (editor.get("selection") as { select: (element: any) => void }).select(
      element,
    );
  }
  function fitCanvas(editor: Modeler) {
    const diagramCanvas = editor.get("canvas") as {
      zoom: (level: string) => void;
      viewbox: (box?: {
        x: number;
        y: number;
        width: number;
        height: number;
      }) => {
        inner: { x: number; y: number; width: number; height: number };
        outer: { width: number; height: number };
      };
    };
    diagramCanvas.zoom("fit-viewport");
    const { inner, outer } = diagramCanvas.viewbox();
    if (
      !inner.width ||
      !inner.height ||
      outer.width <= 120 ||
      outer.height <= 48
    )
      return;
    // Leave space for the BPMN palette so it cannot cover the start or labels.
    const zoom = Math.min(
      1,
      (outer.width - 116) / inner.width,
      (outer.height - 48) / inner.height,
    );
    diagramCanvas.viewbox({
      x: inner.x - 88 / zoom,
      y: inner.y - 24 / zoom,
      width: outer.width / zoom,
      height: outer.height / zoom,
    });
  }
  function fitDiagram() {
    const editor = modeler.current;
    if (!editor) return;
    if (selectedWarning.current) {
      try {
        (
          editor.get("canvas") as {
            removeMarker: (id: string, cls: string) => void;
          }
        ).removeMarker(selectedWarning.current, "semantic-warning");
      } catch {
        /* selected element may have been deleted */
      }
      selectedWarning.current = null;
    }
    (editor.get("selection") as { select: (element: null) => void }).select(
      null,
    );
    fitCanvas(editor);
  }
  function suggestedExportName(format: ExportFormat): string {
    const definitions = (
      modeler.current as unknown as {
        getDefinitions?: () => {
          rootElements?: { $type?: string; name?: string }[];
        };
      }
    )?.getDefinitions?.();
    const processName = definitions?.rootElements?.find(
      (element) => element.$type === "bpmn:Process",
    )?.name;
    return exportFileName(
      processName || snapshot.file_name || importedName.current || "process",
      format,
    );
  }
  async function exportBlob(format: ExportFormat): Promise<Blob> {
    const { xml } = await modeler.current!.saveXML({ format: true });
    const response = await fetch("/api/v1/bpmn/export", {
      method: "POST",
      headers: { ...jsonHeaders, "X-BPMN-Client": "web" },
      body: JSON.stringify({ bpmn: xml, format, scale }),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      setIssues(data?.detail?.issues || []);
      throw new Error(
        data?.detail?.message ||
          `Экспорт не выполнен (HTTP ${response.status})`,
      );
    }
    return response.blob();
  }
  async function saveWithPicker(
    format: ExportFormat,
    pickerPromise: Promise<SaveHandle>,
  ) {
    setBusy(true);
    try {
      const handle = await pickerPromise;
      const blob = await exportBlob(format);
      const writable = await handle.createWritable();
      try {
        await writable.write(blob);
        await writable.close();
      } catch (error) {
        await writable.abort().catch(() => {});
        throw error;
      }
      setStatus(`Текущая схема сохранена (${format.toUpperCase()}).`);
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      if (error instanceof DOMException && error.name === "SecurityError") {
        setExportRequest({
          format,
          name: exportBaseName(suggestedExportName(format), format),
        });
        return;
      }
      setStatus(`Не удалось сохранить файл: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }
  function startExport(format: ExportFormat) {
    const name = suggestedExportName(format);
    const picker = (window as Window & { showSaveFilePicker?: SavePicker })
      .showSaveFilePicker;
    if (!picker) {
      setExportRequest({ format, name: exportBaseName(name, format) });
      return;
    }
    // The picker must be invoked directly from this click, before saveXML or fetch.
    try {
      const pickerPromise = picker.call(window, {
        suggestedName: name,
        excludeAcceptAllOption: true,
        types: [
          {
            description:
              format === "png" ? "Изображение PNG" : "Диаграмма BPMN",
            accept:
              format === "png"
                ? { "image/png": [".png"] }
                : { "application/xml": [".bpmn"] },
          },
        ],
      });
      void saveWithPicker(format, pickerPromise);
    } catch (error) {
      if (error instanceof DOMException && error.name === "SecurityError")
        setExportRequest({ format, name: exportBaseName(name, format) });
      else setStatus(`Не удалось открыть окно сохранения: ${String(error)}`);
    }
  }
  async function saveFallback(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!exportRequest) return;
    const { format } = exportRequest;
    const name = exportFileName(exportRequest.name, format);
    setExportRequest(null);
    setBusy(true);
    try {
      const blob = await exportBlob(format);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setStatus(`Текущая схема экспортирована (${format.toUpperCase()}).`);
    } catch (error) {
      setStatus(`Не удалось экспортировать файл: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }
  validateRef.current = validate;
  // Keep evidence checks in the saved review; suppress this noisy category in the draft UI.
  const warnings = (details?.semantic_issues || []).filter(
    (issue) => issue.kind !== "missing_evidence",
  );
  const groups = Object.values(
    warnings.reduce(
      (all, issue) => {
        const key = JSON.stringify([
          issue.kind,
          issue.confirmation,
          [...(issue.element_ids || [])].sort(),
        ]);
        (all[key] ||= []).push(issue);
        return all;
      },
      {} as Record<string, SemanticIssue[]>,
    ),
  );
  return (
    <section className="diagram-panel" aria-label="Рабочая диаграмма">
      <div className="diagram-toolbar">
        <span>
          {semanticStale
            ? "Ручные изменения · требуется проверка"
            : snapshot.review_status === "verified"
              ? "Автоматически проверено"
              : snapshot.fixture
                ? "Демо fixture"
                : "Черновик"}
        </span>
        <button disabled={!ready || busy || exportBusy} onClick={onReview}>
          Проверить диаграмму
        </button>
        <button
          disabled={!ready || busy || exportBusy}
          onClick={() => startExport("bpmn")}
        >
          Экспорт XML
        </button>
        <button
          disabled={!ready || busy || exportBusy}
          onClick={() => startExport("png")}
        >
          Экспорт PNG
        </button>
        <label>
          PNG{" "}
          <select
            aria-label="Масштаб PNG"
            value={scale}
            onChange={(e) => setScale(Number(e.target.value))}
          >
            <option value={1}>1×</option>
            <option value={2}>2×</option>
            <option value={3}>3×</option>
          </select>
        </label>
        <button className="secondary" disabled={!ready} onClick={fitDiagram}>
          Вся схема
        </button>
      </div>
      <div
        className="canvas"
        ref={canvas}
        aria-label="Редактор BPMN"
        inert={busy}
      />
      {status && <p role="status">{status}</p>}
      {issues.length > 0 && (
        <ul aria-label="Результаты проверки">
          {issues.map((issue, index) => (
            <li key={index}>
              {issue.severity === "error" ? "Ошибка" : "Замечание"}:{" "}
              {issue.message}
              {issue.element_ids?.length ? (
                issue.element_ids.map((id) => (
                  <button
                    className="warning-link"
                    key={id}
                    onClick={() => focusElement(id)}
                  >
                    {elementLabel(id)}
                  </button>
                ))
              ) : (
                <span> · относится ко всей схеме</span>
              )}
            </li>
          ))}
        </ul>
      )}
      {groups.length > 0 && (
        <details className="draft-warning">
          <summary>
            {semanticStale
              ? "Замечания до ручных правок"
              : "Замечания к черновику"}{" "}
            · {warnings.length}
          </summary>
          <ul>
            {groups.map((group, index) => (
              <li
                key={index}
                className={
                  group[0].confirmation === "confirmed"
                    ? "confirmed-conflict"
                    : "uncertain-finding"
                }
              >
                <strong>
                  {semanticIssueLabels[group[0].kind] ||
                    "Проверить соответствие"}
                </strong>
                <span>
                  {" "}
                  ·{" "}
                  {group[0].confirmation === "confirmed"
                    ? "Подтверждённое расхождение"
                    : "Соответствие не подтверждено"}
                  {group.length > 1 ? ` · ${group.length} действий` : ""}
                </span>
                {group[0].element_ids?.map((id) => (
                  <button
                    className="warning-link"
                    key={id}
                    onClick={() => focusElement(id)}
                  >
                    {group[0].anchor_is_context ? "Проверить рядом · " : ""}
                    {elementLabel(id)}
                  </button>
                ))}
                {!group[0].element_ids?.length && (
                  <span> · относится ко всей схеме</span>
                )}
                <details>
                  <summary>Исходные фрагменты и подробности</summary>
                  {group.map((issue, i) => (
                    <div key={i}>
                      {issue.quote && <blockquote>{issue.quote}</blockquote>}
                      <p>{issue.explanation}</p>
                    </div>
                  ))}
                </details>
              </li>
            ))}
          </ul>
        </details>
      )}
      <dialog
        ref={exportDialog}
        className="export-dialog"
        aria-labelledby="export-dialog-title"
        onCancel={() => setExportRequest(null)}
      >
        <form onSubmit={(event) => void saveFallback(event)}>
          <h2 id="export-dialog-title">
            Сохранить {exportRequest?.format === "png" ? "PNG" : "BPMN"}
          </h2>
          <label htmlFor="export-name">Имя файла</label>
          <div className="export-name-row">
            <input
              ref={exportNameInput}
              id="export-name"
              required
              maxLength={110}
              value={exportRequest?.name || ""}
              onChange={(event) =>
                setExportRequest(
                  (current) =>
                    current && { ...current, name: event.target.value },
                )
              }
            />
            <span>.{exportRequest?.format || "bpmn"}</span>
          </div>
          <p>Папку для загрузки выбирают настройки браузера.</p>
          <div className="actions">
            <button type="submit">Сохранить</button>
            <button
              type="button"
              className="secondary"
              onClick={() => setExportRequest(null)}
            >
              Отмена
            </button>
          </div>
        </form>
      </dialog>
    </section>
  );
});
