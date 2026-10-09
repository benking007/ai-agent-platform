/**
 * 品牌柱状图图标（4 根柱：短→中→最高→次高）。
 * 颜色跟随 currentColor（侧栏 / 登录卡片均可复用）。
 */
export default function LogoMark({ className = '' }) {
  return (
    <span className={`sidebar-mark ${className}`.trim()} aria-hidden="true">
      <i />
      <i />
      <i />
      <i />
    </span>
  );
}
