import { chromium, devices } from 'playwright';
import { mkdir } from 'node:fs/promises';

const outDir = process.env.OUT_DIR || '/opt/cursor/artifacts';
const base = process.env.BASE_URL || 'http://127.0.0.1:5174/?demo=1';

await mkdir(outDir, { recursive: true });

const browser = await chromium.launch();
const context = await browser.newContext({ ...devices['iPhone 13'] });
const page = await context.newPage();
await page.goto(base, { waitUntil: 'networkidle' });

await page.getByRole('button', { name: /打开.*贵州茅台/ }).click({ timeout: 15000 });
await page.waitForSelector('.reader-sheet');
await page.screenshot({ path: `${outDir}/reader-sheet-mobile.png`, fullPage: false });

await page.getByRole('button', { name: '分享' }).click();
await page.waitForSelector('[data-testid="share-dialog"]');
await page.screenshot({ path: `${outDir}/mybot-share-select-rounds.png`, fullPage: false });

await page.getByRole('checkbox').first().check();
await page.getByRole('button', { name: '创建分享链接' }).click();
await page.getByRole('button', { name: '创建并复制' }).click();
await page.waitForSelector('#share-public-url');
await page.screenshot({ path: `${outDir}/mybot-share-copied.png`, fullPage: false });

await browser.close();
console.log('saved screenshots to', outDir);
