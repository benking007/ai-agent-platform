const fs = require('node:fs/promises');
const path = require('node:path');

class SessionVault {
  constructor(directory, safeStorage) {
    this.file = path.join(directory, 'session.bin');
    this.safeStorage = safeStorage;
    this.token = null;
    this.pending = Promise.resolve();
  }
  available() {
    return this.safeStorage.isEncryptionAvailable()
      && (!this.safeStorage.getSelectedStorageBackend || this.safeStorage.getSelectedStorageBackend() !== 'basic_text');
  }
  async load() {
    if (!this.available()) return;
    try { this.token = this.safeStorage.decryptString(await fs.readFile(this.file)); }
    catch (error) {
      if (error.code !== 'ENOENT') await fs.unlink(this.file).catch(() => {});
      this.token = null;
    }
  }
  async save(token) {
    if (!this.available()) throw new Error('系统安全存储不可用，无法保存登录凭据');
    if (typeof token !== 'string' || !token || token.length > 16384) throw new Error('Invalid session');
    const encrypted = this.safeStorage.encryptString(token);
    this.pending = this.pending.catch(() => {}).then(async () => {
      await fs.mkdir(path.dirname(this.file), { recursive: true });
      await fs.writeFile(this.file + '.tmp', encrypted, { mode: 0o600 });
      await fs.rename(this.file + '.tmp', this.file);
      this.token = token;
    });
    return this.pending;
  }
  async clear() {
    this.token = null;
    this.pending = this.pending.catch(() => {}).then(async () => {
      await fs.unlink(this.file).catch(error => { if (error.code !== 'ENOENT') throw error; });
      this.token = null;
    });
    return this.pending;
  }
}
module.exports = { SessionVault };
