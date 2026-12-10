type DiagramElement = { type?: string };
type Registry = {
  getAll: () => DiagramElement[];
  getGraphics: (element: DiagramElement) => SVGGElement | null;
};

/** Keep task names inside their actual BPMN shape at every viewport zoom. */
export function fitTaskLabels(viewer: {
  get: (service: string) => unknown;
}): void {
  const registry = viewer.get("elementRegistry") as Registry;
  for (const element of registry.getAll()) {
    if (!element.type?.endsWith("Task")) continue;
    const graphics = registry.getGraphics(element);
    const rect = graphics?.querySelector<SVGRectElement>(".djs-visual > rect");
    const label = graphics?.querySelector<SVGTextElement>("text.djs-label");
    if (!rect || !label) continue;
    if (label.dataset.fitTaskLabel === "true") {
      label.removeAttribute("transform");
      delete label.dataset.fitTaskLabel;
    } else if (label.hasAttribute("transform")) {
      continue;
    }
    const bounds = label.getBBox();
    const shape = rect.getBBox();
    if (!bounds.width || !bounds.height || !shape.width || !shape.height)
      continue;
    const padding = 8;
    const width = shape.width - padding * 2;
    const height = shape.height - padding * 2;
    if (width <= 0 || height <= 0) continue;
    const scale = Math.min(1, width / bounds.width, height / bounds.height);
    if (
      scale >= 0.999 &&
      bounds.x >= shape.x + padding &&
      bounds.y >= shape.y + padding &&
      bounds.x + bounds.width <= shape.x + shape.width - padding &&
      bounds.y + bounds.height <= shape.y + shape.height - padding
    )
      continue;
    const cx = shape.x + shape.width / 2;
    const cy = shape.y + shape.height / 2;
    const tx = bounds.x + bounds.width / 2;
    const ty = bounds.y + bounds.height / 2;
    label.setAttribute(
      "transform",
      `translate(${cx} ${cy}) scale(${scale}) translate(${-tx} ${-ty})`,
    );
    label.dataset.fitTaskLabel = "true";
  }
}
