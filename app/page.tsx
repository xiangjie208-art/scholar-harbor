"use client";

import { useEffect, useMemo, useState } from "react";

const API = "http://127.0.0.1:8765/api";
const PAGE_SIZE = 50;

type Paper = {
  id: string;
  title: string;
  abstract: string;
  authors: string[];
  year: number | null;
  work_type: string;
  venue: string;
  doi: string;
  url: string;
  pdf_url: string;
  oa_status: string;
  cited_by_count: number;
  topic_score: number;
  source_quality_score: number;
  citation_score: number;
  source_metrics: Record<string, number>;
  relevance_score: number;
  relevance_reason: string;
};

type SearchResult = {
  search_id: string;
  total_found: number;
  returned: number;
  warnings: string[];
  intent: {
    english_query: string;
    alternate_queries: string[];
    include_terms: string[];
    exclude_terms: string[];
    explanation: string;
  };
  papers: Paper[];
};

type Job = {
  id: string;
  status: string;
  total: number;
  completed: number;
  failed: number;
  items: Array<{
    paper_id: string;
    status: string;
    message: string;
    file_path: string;
  }>;
};

type Health = {
  services: Record<string, { configured: boolean; model?: string; path?: string }>;
};

type ResultGroup = "journals" | "conference_preprints" | "dissertations" | "all";

function errMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `请求失败（HTTP ${response.status}）`);
  return body as T;
}

export default function Home() {
  const [query, setQuery] = useState("检索利用纳米孔、隧穿电流或电化学方法进行无标记单分子检测的研究，关注能够区分不同核苷酸或氨基酸的方法，包括期刊论文、会议论文、学位论文和预印本，不限年份。排除仅做群体平均测量的研究。");
  const [limit, setLimit] = useState(1000);
  const [yearFrom, setYearFrom] = useState("");
  const [yearTo, setYearTo] = useState("");
  const [aiRerank, setAiRerank] = useState(true);
  const [result, setResult] = useState<SearchResult | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [page, setPage] = useState(1);
  const [activeGroup, setActiveGroup] = useState<ResultGroup>("journals");
  const [loading, setLoading] = useState(false);
  const [diagnosing, setDiagnosing] = useState(false);
  const [error, setError] = useState("");
  const [job, setJob] = useState<Job | null>(null);
  const [notice, setNotice] = useState("");
  const [retrying, setRetrying] = useState("");

  useEffect(() => {
    api<Health>("/health").then(setHealth).catch(() => setHealth(null));
  }, []);

  useEffect(() => {
    if (!job || job.status === "complete") return;
    const timer = window.setInterval(() => {
      api<Job>(`/downloads/${job.id}`).then(setJob).catch(() => undefined);
    }, 1800);
    return () => window.clearInterval(timer);
  }, [job]);

  const groupedPapers = useMemo(() => {
    const papers = result?.papers ?? [];
    if (activeGroup === "journals") return papers.filter((paper) => paper.work_type === "article");
    if (activeGroup === "conference_preprints") return papers.filter((paper) => ["proceedings-article", "preprint"].includes(paper.work_type));
    if (activeGroup === "dissertations") return papers.filter((paper) => paper.work_type === "dissertation");
    return papers;
  }, [result, activeGroup]);
  const groupCounts = useMemo(() => {
    const papers = result?.papers ?? [];
    return {
      journals: papers.filter((paper) => paper.work_type === "article").length,
      conference_preprints: papers.filter((paper) => ["proceedings-article", "preprint"].includes(paper.work_type)).length,
      dissertations: papers.filter((paper) => paper.work_type === "dissertation").length,
      all: papers.length,
    };
  }, [result]);
  const visiblePapers = useMemo(
    () => groupedPapers.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE),
    [groupedPapers, page],
  );
  const pageCount = Math.max(1, Math.ceil(groupedPapers.length / PAGE_SIZE));

  async function search() {
    if (query.trim().length < 3) return;
    setLoading(true);
    setError("");
    setNotice("");
    setSelected(new Set());
    setJob(null);
    try {
      const data = await api<SearchResult>("/search", {
        method: "POST",
        body: JSON.stringify({
          query,
          limit,
          year_from: yearFrom ? Number(yearFrom) : null,
          year_to: yearTo ? Number(yearTo) : null,
          work_types: ["article", "dissertation", "preprint"],
          use_ai_rerank: aiRerank,
        }),
      });
      setResult(data);
      setPage(1);
      setActiveGroup("journals");
    } catch (e) {
      setError(errMessage(e));
    } finally {
      setLoading(false);
    }
  }

  function toggle(id: string) {
    setSelected((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else if (next.size < 25) next.add(id);
      else setNotice("为遵守合理使用要求，单个下载队列最多加入 25 篇；校园订阅全文还会采用单并发和较长间隔。");
      return next;
    });
  }

  function togglePage() {
    setSelected((previous) => {
      const next = new Set(previous);
      const allSelected = visiblePapers.every((paper) => next.has(paper.id));
      for (const paper of visiblePapers) {
        if (allSelected) next.delete(paper.id);
        else if (next.size < 25) next.add(paper.id);
      }
      return next;
    });
  }

  async function enqueue() {
    if (!result || !selected.size) return;
    setError("");
    setNotice("");
    try {
      const created = await api<{ job_id: string; status: string }>("/downloads", {
        method: "POST",
        body: JSON.stringify({ search_id: result.search_id, paper_ids: [...selected] }),
      });
      setJob({ id: created.job_id, status: created.status, total: selected.size, completed: 0, failed: 0, items: [] });
      const acsCount = result.papers.filter((paper) => selected.has(paper.id) && paper.doi.startsWith("10.1021/")).length;
      setNotice(acsCount
        ? `下载队列已启动，其中有 ${acsCount} 篇 ACS 文献。普通 Edge 中的 Scholar Harbor 扩展会在通过验证后自动下载，临时文件与最终文件都位于 D 盘；首次使用新版流程前请关闭旧的 ACS 专用 Edge 窗口。`
        : "下载队列已启动。开放全文会优先处理；校园订阅文献保持单并发和间隔访问。");
    } catch (e) {
      setError(errMessage(e));
    }
  }

  async function diagnose() {
    setDiagnosing(true);
    setError("");
    try {
      const data = await api<Record<string, unknown>>("/diagnostics");
      setNotice(`诊断完成：${JSON.stringify(data, null, 2)}`);
    } catch (e) {
      setError(errMessage(e));
    } finally {
      setDiagnosing(false);
    }
  }

  async function openInEdge(paper: Paper) {
    try {
      const data = await api<{ message: string }>("/browser/open", {
        method: "POST",
        body: JSON.stringify({ url: paper.url || `https://doi.org/${paper.doi}` }),
      });
      setNotice(data.message);
    } catch (e) {
      setError(errMessage(e));
    }
  }

  async function retryWithEdge(paperId: string) {
    if (!job) return;
    const paper = result?.papers.find((candidate) => candidate.id === paperId);
    setRetrying(paperId);
    setError("");
    try {
      await api(`/downloads/${job.id}/retry/${paperId}`, { method: "POST" });
      setJob({ ...job, status: "running" });
      setNotice(paper?.doi.startsWith("10.1021/")
        ? "已启动普通 Edge。完成 ACS/CARSI 验证后，Scholar Harbor 扩展会调用 Edge 下载 PDF；文件校验后将自动链接 Zotero。"
        : "正在重新尝试开放来源；若仍失败，将自动用校园网直连 Edge 打开出版社 PDF、保存、校验并关闭窗口。");
    } catch (e) {
      setError(errMessage(e));
    } finally {
      setRetrying("");
    }
  }

  const configured = health?.services ?? {};

  return (
    <main>
      <header className="topbar">
        <a className="brand" href="#top" aria-label="Scholar Harbor 首页">
          <span className="brandMark">SH</span>
          <span><strong>Scholar Harbor</strong><small>本地文献工作台</small></span>
        </a>
        <div className="statusStrip" aria-label="服务状态">
          <Status label="OpenAlex" ok={configured.openalex?.configured} />
          <Status label="DeepSeek" ok={configured.deepseek?.configured} />
          <Status label="Zotero" ok={configured.zotero?.configured} />
          <button className="quietButton" onClick={diagnose} disabled={diagnosing}>{diagnosing ? "检测中…" : "连接诊断"}</button>
        </div>
      </header>

      <section className="hero" id="top">
        <div className="heroCopy">
          <p className="eyebrow">DISCOVER · REVIEW · COLLECT</p>
          <h1>把研究问题，变成一套<br /><em>可选择的真实文献。</em></h1>
          <p>DeepSeek 理解你的意图，OpenAlex 执行可追溯检索；你决定纳入哪些论文，程序再通过开放来源或校园权限获取全文并链接进 Zotero。</p>
        </div>
        <div className="principleCard">
          <span>工作原则</span>
          <strong>先检索，再选择，后下载。</strong>
          <p>不会自动下载整个结果集，不绕过验证码或访问控制。</p>
        </div>
      </section>

      <section className="searchPanel" aria-label="文献检索">
        <label htmlFor="research-need">描述你想寻找的文献</label>
        <textarea id="research-need" value={query} onChange={(e) => setQuery(e.target.value)} rows={5} />
        <div className="controls">
          <label>候选上限
            <select value={limit} onChange={(e) => setLimit(Number(e.target.value))}>
              <option value={300}>快速 · 300</option>
              <option value={1000}>标准 · 1,000</option>
              <option value={3000}>深度 · 3,000</option>
            </select>
          </label>
          <label>起始年份<input inputMode="numeric" placeholder="不限" value={yearFrom} onChange={(e) => setYearFrom(e.target.value.replace(/\D/g, "").slice(0, 4))} /></label>
          <label>截止年份<input inputMode="numeric" placeholder="不限" value={yearTo} onChange={(e) => setYearTo(e.target.value.replace(/\D/g, "").slice(0, 4))} /></label>
          <label className="switchLabel"><input type="checkbox" checked={aiRerank} onChange={(e) => setAiRerank(e.target.checked)} /><span />AI 精排前 200 篇</label>
          <button className="primaryButton" onClick={search} disabled={loading}>{loading ? "正在检索与排序…" : "开始检索"}</button>
        </div>
        <p className="hint">包含期刊、会议、学位论文与预印本；不检索中文数据库。标准模式通常需要数十秒。</p>
      </section>

      {error && <div className="message error"><strong>操作未完成</strong><pre>{error}</pre></div>}
      {notice && <div className="message notice"><strong>状态</strong><pre>{notice}</pre></div>}

      {result && (
        <section className="resultsSection">
          <div className="resultsHeader">
            <div>
              <p className="eyebrow">SEARCH RESULT</p>
              <h2>{result.returned.toLocaleString()} 篇候选文献</h2>
              <p>数据库约命中 {result.total_found.toLocaleString()} 条；期刊论文按主题、期刊质量代理与文章影响综合排序。</p>
            </div>
            <div className="selectionBox">
              <span>已选择</span><strong>{selected.size}</strong>
              <button className="primaryButton" onClick={enqueue} disabled={!selected.size}>下载并链接到 Zotero</button>
            </div>
          </div>

          <details className="intentBox">
            <summary>查看本次检索策略</summary>
            <div><strong>主检索式</strong><code>{result.intent.english_query}</code></div>
            {!!result.intent.alternate_queries.length && <div><strong>补充检索式</strong><code>{result.intent.alternate_queries.join(" · ")}</code></div>}
            <p>{result.intent.explanation}</p>
            {result.warnings.map((warning) => <p className="warning" key={warning}>{warning}</p>)}
          </details>

          <div className="resultTabs" role="tablist" aria-label="文献类型">
            <ResultTab label="期刊论文" count={groupCounts.journals} active={activeGroup === "journals"} onClick={() => { setActiveGroup("journals"); setPage(1); }} />
            <ResultTab label="会议与预印本" count={groupCounts.conference_preprints} active={activeGroup === "conference_preprints"} onClick={() => { setActiveGroup("conference_preprints"); setPage(1); }} />
            <ResultTab label="学位论文" count={groupCounts.dissertations} active={activeGroup === "dissertations"} onClick={() => { setActiveGroup("dissertations"); setPage(1); }} />
            <ResultTab label="全部" count={groupCounts.all} active={activeGroup === "all"} onClick={() => { setActiveGroup("all"); setPage(1); }} />
          </div>

          <div className="tableToolbar">
            <button className="quietButton" onClick={togglePage}>{visiblePapers.every((p) => selected.has(p.id)) ? "取消本页" : "选择本页"}</button>
            <span>本类 {groupedPapers.length} 篇 · 第 {page} / {pageCount} 页 · 每页 {PAGE_SIZE} 篇</span>
          </div>

          <div className="paperList">
            {visiblePapers.map((paper, index) => (
              <article className={`paperCard ${selected.has(paper.id) ? "selected" : ""}`} key={paper.id}>
                <label className="paperSelect" aria-label={`选择 ${paper.title}`}><input type="checkbox" checked={selected.has(paper.id)} onChange={() => toggle(paper.id)} /><span /></label>
                <div className="rank">{String((page - 1) * PAGE_SIZE + index + 1).padStart(2, "0")}</div>
                <div className="paperBody">
                  <div className="paperMeta">
                    <span>{paper.work_type}</span>
                    {paper.work_type === "article" && <span className="journalTag" title={paper.venue || "期刊名称未知"}>期刊 · {paper.venue || "名称未知"}</span>}
                    <span>{paper.year || "年份未知"}</span>
                    <span>{paper.oa_status === "closed" ? "校园权限" : "开放获取"}</span>
                  </div>
                  <h3><a href={paper.url} target="_blank" rel="noreferrer">{paper.title}</a></h3>
                  <p className="authors">{paper.authors.slice(0, 6).join(" · ")}{paper.authors.length > 6 ? " 等" : ""}</p>
                  <p className="venue">{paper.venue || "来源未标注"}{paper.doi ? ` · DOI ${paper.doi}` : ""}</p>
                  <p className="reason">{paper.relevance_reason}</p>
                  <details><summary>摘要</summary><p>{paper.abstract || "OpenAlex 未提供摘要。"}</p></details>
                </div>
                <div className="score">
                  <strong>{Math.round(paper.relevance_score)}</strong><small>综合分</small>
                  <div className="scoreBreakdown">
                    <span>主题 {Math.round(paper.topic_score)}</span>
                    {paper.work_type === "article" && <span title="OpenAlex 2 年平均被引与 h-index 的候选集百分位代理；不是影响因子。">期刊 {Math.round(paper.source_quality_score)}</span>}
                    <span>文章影响 {Math.round(paper.citation_score)}</span>
                  </div>
                  <span>{paper.cited_by_count.toLocaleString()} 次引用</span><button onClick={() => openInEdge(paper)}>Edge 直连</button>
                </div>
              </article>
            ))}
          </div>

          <nav className="pagination" aria-label="结果分页">
            <button disabled={page <= 1} onClick={() => { setPage((p) => p - 1); scrollTo({ top: 650, behavior: "smooth" }); }}>上一页</button>
            <span>{page} / {pageCount}</span>
            <button disabled={page >= pageCount} onClick={() => { setPage((p) => p + 1); scrollTo({ top: 650, behavior: "smooth" }); }}>下一页</button>
          </nav>
        </section>
      )}

      {job && (
        <aside className="jobPanel" aria-live="polite">
          <div><span>下载队列</span><strong>{job.status === "complete" ? "已完成" : "处理中"}</strong></div>
          <progress value={job.completed + job.failed} max={job.total} />
          <p>{job.completed} 成功 · {job.failed} 需处理 · 共 {job.total} 篇</p>
          <div className="jobItems">{job.items.map((item) => (
            <div key={item.paper_id} className={`jobItem ${item.status}`}>
              <p><strong>{jobStatusLabel(item.status)}</strong> {result?.papers.find((paper) => paper.id === item.paper_id)?.title || item.paper_id}</p>
              <p>{item.message}</p>
              {item.status === "needs_login" && <button onClick={() => retryWithEdge(item.paper_id)} disabled={retrying === item.paper_id}>{retrying === item.paper_id ? "正在重试…" : (result?.papers.find((paper) => paper.id === item.paper_id)?.doi.startsWith("10.1021/") ? "用普通 Edge 重试" : "用校园网直连 Edge 重试")}</button>}
            </div>
          ))}</div>
        </aside>
      )}

      <footer><span>Scholar Harbor</span><p>本地运行 · 密钥不离开电脑 · 遵守南方科技大学电子资源合理使用规定</p></footer>
    </main>
  );
}

function Status({ label, ok }: { label: string; ok?: boolean }) {
  return <span className={`serviceStatus ${ok ? "ok" : "off"}`}><i />{label}</span>;
}

function ResultTab({ label, count, active, onClick }: { label: string; count: number; active: boolean; onClick: () => void }) {
  return <button role="tab" aria-selected={active} className={active ? "active" : ""} onClick={onClick}><span>{label}</span><strong>{count}</strong></button>;
}

function jobStatusLabel(status: string) {
  return ({ complete: "已完成", needs_login: "需处理", checking_zotero: "检查 Zotero", browser_login: "浏览器下载", failed: "失败", queued: "排队中" } as Record<string, string>)[status] || status;
}
