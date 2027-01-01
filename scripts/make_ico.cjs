// Zero-dependency PNG-in-ICO builder (Windows Vista+ compatible .ico)
const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..');
const srcPng = path.join(ROOT, 'public', 'alya_anime_waifu.png');
const outDir = path.join(ROOT, 'build');
const outIco = path.join(outDir, 'icon.ico');

fs.mkdirSync(outDir, { recursive: true });
const pngData = fs.readFileSync(srcPng);

// ICONDIR (6 bytes) + ICONDIRENTRY (16 bytes) + PNG payload
const header = Buffer.alloc(22);
header.writeUInt16LE(0, 0);      // reserved
header.writeUInt16LE(1, 2);      // type: 1 = icon
header.writeUInt16LE(1, 4);      // image count
header.writeUInt8(0, 6);         // width (0 = 256)
header.writeUInt8(0, 7);         // height (0 = 256)
header.writeUInt8(0, 8);         // color count
header.writeUInt8(0, 9);         // reserved
header.writeUInt16LE(1, 10);     // planes
header.writeUInt16LE(32, 12);    // bit count
header.writeUInt32LE(pngData.length, 14);
header.writeUInt32LE(22, 18);    // offset to image data

fs.writeFileSync(outIco, Buffer.concat([header, pngData]));
console.log(`Generated ${outIco} (${pngData.length + 22} bytes)`);
