export type ExportFormat = "bpmn" | "png";

export function exportBaseName(value: string, format?: ExportFormat): string {
  const withoutExtension = format
    ? value.replace(new RegExp(`\\.${format}$`, "i"), "")
    : value.replace(/\.(?:bpmn|xml)$/i, "");
  const cleaned = withoutExtension
    .replace(/[<>:"/\\|?*\u0000-\u001f\u007f]/g, " ")
    .replace(/\s+/g, " ")
    .replace(/[. ]+$/g, "")
    .trim()
    .slice(0, 100);
  if (!cleaned || /^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i.test(cleaned))
    return "process";
  return cleaned;
}

export function exportFileName(value: string, format: ExportFormat): string {
  return `${exportBaseName(value, format)}.${format}`;
}
