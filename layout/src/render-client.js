import Viewer from 'bpmn-js/lib/Viewer';
import { fitTaskLabels } from './fit-task-labels.js';
window.renderBpmn = async (xml, scale) => {
  const viewer = new Viewer({ container: document.getElementById('canvas') });
  try {
    const { warnings } = await viewer.importXML(xml);
    if (warnings.length) throw new Error('BPMN_IMPORT_WARNINGS');
    await document.fonts.ready;
    fitTaskLabels(viewer);
    const { svg } = await viewer.saveSVG();
    const documentSvg = new DOMParser().parseFromString(svg, 'image/svg+xml').documentElement;
    const width = Number(documentSvg.getAttribute('width')) + 48;
    const height = Number(documentSvg.getAttribute('height')) + 48;
    if (!Number.isFinite(width * height) || width <= 48 || height <= 48 || Math.ceil(width * scale) * Math.ceil(height * scale) > 16_000_000) {
      throw new Error('IMAGE_TOO_LARGE');
    }
    const canvas = document.createElement('canvas');
    canvas.width = Math.ceil(width * scale); canvas.height = Math.ceil(height * scale);
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, canvas.width, canvas.height);
    const image = new Image();
    // The font is embedded in the SVG, so rasterization never needs a network fetch.
    const fontStyle = document.createElementNS('http://www.w3.org/2000/svg', 'style');
    fontStyle.textContent = window.fontCss;
    documentSvg.insertBefore(fontStyle, documentSvg.firstChild);
    const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(documentSvg)], { type: 'image/svg+xml' }));
    try {
      await new Promise((resolve, reject) => { image.onload = resolve; image.onerror = reject; image.src = url; });
      ctx.drawImage(image, 24 * scale, 24 * scale, (width-48)*scale, (height-48)*scale);
      return canvas.toDataURL('image/png').split(',')[1];
    } finally { URL.revokeObjectURL(url); }
  } finally { viewer.destroy(); }
};
