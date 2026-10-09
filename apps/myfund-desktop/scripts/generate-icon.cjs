// Rasterize the existing web favicon geometry; no external imaging dependency.
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');
const crc32 = bytes => {
  let value = 0xffffffff;
  for (const byte of bytes) {
    value ^= byte;
    for (let i = 0; i < 8; i++) value = (value >>> 1) ^ ((value & 1) ? 0xedb88320 : 0);
  }
  return (value ^ 0xffffffff) >>> 0;
};
function chunk(type, data) {
  const name = Buffer.from(type), size = Buffer.alloc(4), crc = Buffer.alloc(4);
  size.writeUInt32BE(data.length); crc.writeUInt32BE(crc32(Buffer.concat([name, data])));
  return Buffer.concat([size, name, data, crc]);
}
function inside(x, y, left, top, width, height, radius) {
  if (x < left || y < top || x >= left + width || y >= top + height) return false;
  const cx = Math.max(left + radius, Math.min(x, left + width - radius));
  const cy = Math.max(top + radius, Math.min(y, top + height - radius));
  return (x - cx) ** 2 + (y - cy) ** 2 <= radius ** 2;
}
function png(size) {
  const raw = Buffer.alloc(size * (size * 4 + 1));
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    // 4× supersampling preserves rounded edges at small taskbar sizes.
    let r = 0, alpha = 0;
    for (let sy = 0; sy < 4; sy++) for (let sx = 0; sx < 4; sx++) {
      const px = (x + (sx + .5) / 4) * 32 / size, py = (y + (sy + .5) / 4) * 32 / size;
      if (!inside(px, py, 0, 0, 32, 32, 8)) continue;
      alpha++;
      const white = [[5, 19.5, 4, 9], [11, 15.5, 4, 13], [17, 11, 4, 17.5], [23, 17.5, 4, 11]]
        .some(rect => inside(px, py, ...rect, 1.5));
      r += white ? 255 : 10;
    }
    const offset = y * (size * 4 + 1) + 1 + x * 4;
    raw[offset] = raw[offset + 1] = raw[offset + 2] = alpha ? Math.round(r / alpha) : 0;
    raw[offset + 3] = Math.round(alpha * 255 / 16);
  }
  const header = Buffer.alloc(13); header.writeUInt32BE(size); header.writeUInt32BE(size, 4); header[8] = 8; header[9] = 6;
  return Buffer.concat([Buffer.from([137,80,78,71,13,10,26,10]), chunk('IHDR', header), chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]);
}
const sizes = [16, 32, 48, 256], images = sizes.map(png);
const icoHeader = Buffer.alloc(6 + sizes.length * 16); icoHeader.writeUInt16LE(1, 2); icoHeader.writeUInt16LE(sizes.length, 4);
let offset = icoHeader.length;
sizes.forEach((size, index) => {
  const entry = 6 + index * 16;
  icoHeader[entry] = icoHeader[entry + 1] = size === 256 ? 0 : size;
  icoHeader.writeUInt16LE(1, entry + 4); icoHeader.writeUInt16LE(32, entry + 6);
  icoHeader.writeUInt32LE(images[index].length, entry + 8); icoHeader.writeUInt32LE(offset, entry + 12);
  offset += images[index].length;
});
const assets = path.join(__dirname, '../assets'); fs.mkdirSync(assets, { recursive: true });
fs.writeFileSync(path.join(assets, 'icon.ico'), Buffer.concat([icoHeader, ...images]));
// Retina Dock/app icons need 1024px; ICO keeps its Windows-specific 16–256px set.
fs.writeFileSync(path.join(assets, 'icon.png'), png(1024));
