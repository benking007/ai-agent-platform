import dingtalk from '../assets/connector-icons/dingtalk.png';
import docling from '../assets/connector-icons/docling.svg';
import fmp from '../assets/connector-icons/fmp.png';
import github from '../assets/connector-icons/github.svg';
import gmail from '../assets/connector-icons/gmail.svg';
import google from '../assets/connector-icons/google.svg';
import gsheets from '../assets/connector-icons/gsheets.svg';
import notion from '../assets/connector-icons/notion.svg';
import tavily from '../assets/connector-icons/tavily.svg';

// 运行时只读仓库内文件。来源：
// gmail  https://commons.wikimedia.org/wiki/File:Gmail_icon_(2020).svg
// google https://commons.wikimedia.org/wiki/File:Google_Drive_icon_(2020).svg
// gsheets https://commons.wikimedia.org/wiki/File:Google_Sheets_2020_Logo.svg
// github https://github.com/gilbarbara/logos/blob/master/logos/github-icon.svg
// notion https://github.com/gilbarbara/logos/blob/master/logos/notion-icon.svg
// tavily https://www.tavily.com/logos/tavily-mark-black.svg
// docling https://artwork.lfaidata.foundation/projects/docling/icon/color/docling-icon-color.svg
// dingtalk / dingdoc / dingtable 钉钉官网 favicon
//   https://gw.alicdn.com/imgextra/i3/O1CN014ZbI6ZTEhdC0ttN2_!!6000000003783-2-tps-444-444.png
// fmp https://site.financialmodelingprep.com/images/logo/fmp-new-logo.png
// tushare、用户文件、持仓台账没有可随包分发的产品标，走色块兜底。

export const CONNECTOR_ICON_SRC = {
  gmail,
  google,
  gsheets,
  github,
  notion,
  tavily,
  docling,
  dingtalk,
  dingdoc: dingtalk,
  dingtable: dingtalk,
  fmp,
};

export const CONNECTOR_ICON_FALLBACK = {
  tushare: { color: '#C2410C', glyph: 'T' },
  files: { color: '#0F766E', glyph: '文' },
  ledger: { color: '#1D4ED8', glyph: '账' },
  // 市场里的 Google 分组入口。产品标在安装弹窗的每一行，这里不借用云端硬盘图标。
  'google-apps': { color: '#1A73E8', glyph: 'G' },
};

export default function ConnectorIcon({ slug, size = 24 }) {
  const src = CONNECTOR_ICON_SRC[slug];
  if (src) {
    return (
      <img
        className="connector-icon"
        src={src}
        alt=""
        width={size}
        height={size}
        draggable={false}
      />
    );
  }
  const fallback = CONNECTOR_ICON_FALLBACK[slug] || {
    color: '#667085',
    glyph: String(slug || '?').slice(0, 1).toUpperCase(),
  };
  return (
    <span
      className="mention-mark connector-icon-fallback"
      style={{ background: fallback.color, width: size, height: size }}
      aria-hidden="true"
    >
      {fallback.glyph}
    </span>
  );
}
