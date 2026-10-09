// Assemble only generated Web assets and verified installers. Never copy the
// source tree, node_modules, environment files or desktop credentials to a site.
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const { pathToFileURL } = require('node:url');
const root = path.resolve(__dirname, '..');

async function sha256(file) {
  const hash = crypto.createHash('sha256');
  for await (const chunk of fs.createReadStream(file)) hash.update(chunk);
  return hash.digest('hex');
}
async function validateInstaller(file, extension) {
  const handle = await fsp.open(file, 'r');
  try {
    const { size } = await handle.stat();
    if (size < 1024 * 1024) throw new Error(`Installer is unexpectedly small: ${file}`);
    const magic = Buffer.alloc(4);
    await handle.read(magic, 0, 4, extension === '.dmg' ? size - 512 : 0);
    if (extension === '.dmg' ? magic.toString() !== 'koly' : magic.subarray(0, 2).toString() !== 'MZ') {
      throw new Error(`Not an ${extension} installer: ${file}`);
    }
    return size;
  } finally { await handle.close(); }
}
async function assemble() {
  const { version } = require('../package.json');
  const catalog = await import(pathToFileURL(path.resolve(root, '../myfund-web/src/lib/desktopDownloads.js')).href);
  if (catalog.DESKTOP_VERSION !== version) throw new Error('Download UI and installer versions differ');
  const webDist = path.resolve(root, '../myfund-web/dist');
  const index = await fsp.readFile(path.join(webDist, 'index.html'), 'utf8');
  if (!index.includes('/assets/')) throw new Error('Build myfund-web before assembling the website');
  const outputRoot = path.join(root, '.artifacts/site-release');
  const destination = path.join(outputRoot, version);
  if (fs.existsSync(destination)) throw new Error(`Preserving existing release: ${destination}`);
  const packages = path.join(root, '.artifacts/public', version);
  // Fail before writing if even one advertised download is missing or invalid.
  const artifacts = [];
  for (const item of catalog.DESKTOP_DOWNLOADS) {
    const source = path.join(packages, item.file);
    artifacts.push({ ...item, bytes: await validateInstaller(source, path.extname(item.file)), sha256: await sha256(source) });
  }
  await fsp.mkdir(outputRoot, { recursive: true });
  const temporary = await fsp.mkdtemp(path.join(outputRoot, `${version}-prepare-`));
  const site = path.join(temporary, 'site');
  await fsp.cp(webDist, site, { recursive: true });
  const downloads = path.join(site, 'downloads/myfund', version);
  await fsp.mkdir(downloads, { recursive: true });
  for (const item of artifacts) {
    const target = path.join(downloads, item.file);
    await fsp.copyFile(path.join(packages, item.file), target);
    if (await sha256(target) !== item.sha256) throw new Error(`Copy checksum mismatch: ${item.file}`);
  }
  await fsp.writeFile(path.join(downloads, 'SHA256SUMS'), artifacts.map(a => `${a.sha256}  ${a.file}`).join('\n') + '\n');
  await fsp.writeFile(path.join(downloads, 'release.json'), JSON.stringify({ version, createdAt: new Date().toISOString(),
    distributionSigned: false, notarized: false, artifacts }, null, 2) + '\n');
  await fsp.rename(temporary, destination);
  console.log(`Upload-ready site: ${path.join(destination, 'site')}`);
}
if (require.main === module) assemble().catch(error => { console.error(error.message); process.exitCode = 1; });
module.exports = { sha256, validateInstaller };
