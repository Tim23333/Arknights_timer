const tags = new Set(['path', 'ellipse', 'circle', 'rect', 'polygon', 'polyline', 'g']);
const attributes = new Set(('d points cx cy r rx ry x y width height fill stroke stroke-width ' +
  'stroke-dasharray stroke-linejoin stroke-linecap transform opacity fill-opacity stroke-opacity').split(' '));
const svgNamespace = 'http://www.w3.org/2000/svg';

// The local preview runs before the settings reach the server. Build the same
// geometry-only fragment here, including for a pasted complete SVG document.
export function frameSvgClean(code) {
  if (typeof code !== 'string' || !code.trim() || code.length > 8000 || /<!|<\?/.test(code)) return '';
  const parsed = new DOMParser().parseFromString('<g>' + code + '</g>', 'application/xml');
  if (parsed.querySelector('parsererror')) return '';
  let root = parsed.documentElement;
  if (root.children.length === 1 && root.firstElementChild.localName === 'svg') root = root.firstElementChild;
  if (root.namespaceURI && root.namespaceURI !== svgNamespace) return '';
  const output = document.implementation.createDocument(null, 'g');
  function copyChildren(source, target) {
    for (const node of source.childNodes) {
      if (node.nodeType === Node.TEXT_NODE && !node.textContent.trim()) continue;
      if (node.nodeType !== Node.ELEMENT_NODE || !tags.has(node.localName)
          || (node.namespaceURI && node.namespaceURI !== svgNamespace)) return false;
      const clean = output.createElement(node.localName);
      for (const {name, value, namespaceURI} of node.attributes) {
        if (namespaceURI === 'http://www.w3.org/2000/xmlns/') continue;
        if (!attributes.has(name) || !/^[a-zA-Z0-9#(),.%+\s-]*$/.test(value)
            || /url|expression/i.test(value)) return false;
        clean.setAttribute(name, value);
      }
      if (!copyChildren(node, clean)) return false;
      target.appendChild(clean);
    }
    return true;
  }
  if (!copyChildren(root, output.documentElement)) return '';
  const serializer = new XMLSerializer();
  return Array.from(output.documentElement.children, child => serializer.serializeToString(child)).join('');
}
