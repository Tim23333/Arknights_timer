export const tilePitch = 50;
const tilt = Math.PI / 6;
const sine = Math.sin(tilt);
const cosine = Math.cos(tilt);

/** The map uses bottom-left coordinates, while the viewport uses CSS pixels. */
export function createBoardProjection(rows, cols, depth) {
  const planeWidth = cols * tilePitch;
  const planeHeight = rows * tilePitch;
  const width = Math.max(664, planeWidth + 100);
  const height = planeHeight + 94;
  const centerX = width / 2;
  const centerY = height / 2;
  const distance = Math.max(900, planeHeight / 2 + 240);

  function point(col, row, lift = 0) {
    const x = (col + .5 - cols / 2) * tilePitch;
    const y = (rows / 2 - row - .5) * tilePitch;
    if (!depth) return {x:centerX + x, y:centerY + y, scale:1};
    const scale = distance / (distance - y * sine - lift * cosine);
    return {x:centerX + x * scale, y:centerY + (y * cosine - lift * sine) * scale, scale};
  }

  function quad(col, row, lift = 0, half = .48) {
    return [point(col - half,row + half,lift), point(col + half,row + half,lift),
      point(col + half,row - half,lift), point(col - half,row - half,lift)];
  }

  // Leave room for the faces and markers that project beyond the base plane.
  const bounds = [0, 48].flatMap(lift => [
    point(-.5,-.5,lift), point(cols - .5,-.5,lift),
    point(-.5,rows - .5,lift), point(cols - .5,rows - .5,lift),
  ]);
  const left = Math.min(0, ...bounds.map(p => p.x - 18));
  const right = Math.max(width, ...bounds.map(p => p.x + 18));
  const top = Math.min(0, ...bounds.map(p => p.y - 24));
  const bottom = Math.max(height, ...bounds.map(p => p.y + 24));
  return {point,quad,width,height,planeWidth,planeHeight,distance,
    planeLeft:(width - planeWidth) / 2,planeTop:(height - planeHeight) / 2,
    extent:{left,top,width:right - left,height:bottom - top}};
}

export function polygonBounds(points) {
  const x = Math.min(...points.map(p => p.x));
  const y = Math.min(...points.map(p => p.y));
  return {x,y,width:Math.max(...points.map(p => p.x)) - x,height:Math.max(...points.map(p => p.y)) - y};
}

export function polygonContains(points, x, y) {
  return points.every((a, index) => {
    const b = points[(index + 1) % points.length];
    return (b.x - a.x) * (y - a.y) >= (b.y - a.y) * (x - a.x);
  });
}
