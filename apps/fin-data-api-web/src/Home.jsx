import { Link } from 'react-router-dom';
import { available, categoryPath, curlExample, operationKey, requestExample } from './api.js';
import { ErrorNotice, Icon, OperationCard } from './components.jsx';

export default function Home({ operations, loading, error, retry }) {
  const ready = operations.filter(available);
  const featured = ready.slice(0, 3);
  return (
    <main>
      <section className="hero">
        <div>
          <p className="eyebrow">
            <span />
            金融数据 · 开发者平台
          </p>
          <h1>
            让金融数据
            <br />
            <span>连接你的应用。</span>
          </h1>
          <p className="hero-description">
            统一调用行情、基金与研究数据。从查阅文档到获取密钥，用一套清晰的接口构建你的产品。
          </p>
          <div className="hero-actions">
            <Link to="/docs" className="button primary">
              浏览接口文档
              <Icon />
            </Link>
            <Link to="/console/keys" className="button">
              获取 API Key
            </Link>
          </div>
          <div className="hero-facts">
            <span>
              <strong>{loading ? '—' : ready.length}</strong> 已开放接口
            </span>
            <span>
              <strong>
                {loading
                  ? '—'
                  : new Set(operations.map((operation) => categoryPath(operation)[0])).size}
              </strong>{' '}
              数据分类
            </span>
            <span>
              <strong>JSON</strong> 统一响应
            </span>
          </div>
        </div>
        <div className="hero-code">
          <div className="terminal-head">
            <span />
            <span />
            <span />
            <p>你的第一个请求</p>
          </div>
          <pre>
            <code>
              {featured[0]
                ? curlExample(featured[0], requestExample(featured[0]), window.location.origin)
                : "curl -sS '/api/compat/v1/health'"}
            </code>
          </pre>
          <div className="terminal-bottom">
            <span className="status-dot" /> HTTPS · apiKey 鉴权
          </div>
        </div>
      </section>
      <ErrorNotice error={error} retry={retry} />
      <section className="section">
        <div className="section-heading">
          <div>
            <p className="eyebrow">从这里开始</p>
            <h2>三步接入数据</h2>
          </div>
        </div>
        <div className="steps-grid">
          {[
            ['01', '登录你的账号', '使用 Invstbot 账号进入开发者控制台。'],
            ['02', '创建 API Key', '创建专属密钥，按需轮换和管理访问。'],
            ['03', '选择接口并调用', '查看参数和字段说明，在线验证真实响应。'],
          ].map(([number, title, text]) => (
            <article className="step" key={number}>
              <span>{number}</span>
              <h3>{title}</h3>
              <p>{text}</p>
            </article>
          ))}
        </div>
      </section>
      <section className="section">
        <div className="section-heading">
          <div>
            <p className="eyebrow">接口探索</p>
            <h2>从常用数据开始</h2>
          </div>
          <Link className="text-link" to="/docs">
            全部接口
            <Icon />
          </Link>
        </div>
        {loading ? (
          <p className="muted" role="status">
            正在读取接口目录…
          </p>
        ) : (
          <div className="cards-grid">
            {featured.map((operation) => (
              <OperationCard key={operationKey(operation)} operation={operation} />
            ))}
          </div>
        )}
        {!loading && !error && !featured.length ? (
          <p className="empty">接口目录暂未发布，请稍后查看。</p>
        ) : null}
      </section>
    </main>
  );
}
