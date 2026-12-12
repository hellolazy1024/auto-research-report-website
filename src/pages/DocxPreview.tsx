import { lazy, Suspense, useEffect, useMemo } from "react";
import { Link, Route, Routes, useLocation, useMatch, useParams, useSearchParams } from "react-router-dom";
import type { FlowIndex } from "./chapter-intros";
import { localReports, useJson, type Catalog, type Report } from "./report-preview-data";
import type { TopicIndex } from "./TopicPages";
import { loadTopicDirectory } from "./topic-directory-loader";
import SiteLayout from "../shell/SiteLayout";
import { AsyncLoadBoundary, PageLoadError } from "../shell/AsyncLoadBoundary";
import "../views/report-controls.css";

// Preload and render must share CSS failures as well as the imported module.
function loadOnce<T>(load: () => Promise<T>) {
  let promise: Promise<T> | undefined;
  return () => (promise ??= load());
}
const loadOverview = loadOnce(() => import("../views/OverviewPage"));
const loadArchive = loadOnce(() => import("../views/ArchivePage"));
const OverviewPage = lazy(loadOverview);
const ArchivePage = lazy(loadArchive);

const DailyReportReader = lazy(() => import("./DailyReportReader"));
const TopicPages = lazy(() => import("./TopicPages"));
const TopicDirectoryRoute = lazy(loadTopicDirectory);
const Contributors = lazy(() => import("./Contributors"));
const ResearchQuery = lazy(() => import("./ResearchQuery"));
const ContentFeedback = lazy(() => import("./ContentFeedback"));
const PageContentFeedback = lazy(() => import("./PageContentFeedback").then(m=>({default:m.PageContentFeedback})));
const PinnedPublicPage = lazy(() => import("./PageContentFeedback").then(m=>({default:m.PinnedPublicPage})));
const WorkloadAnalysis = lazy(() => import("./WorkloadAnalysis"));
const GroupMods = lazy(() => import("./GroupMods"));
const AuthLoginPage = lazy(() => import("./AuthLoginPage"));
const AuthRegisterPage = lazy(() => import("./AuthRegisterPage"));

function ReaderRoute({ catalog, days }: { catalog: Catalog; days: string[] }) {
  const { day: requestedDay } = useParams();
  const day = !requestedDay || requestedDay === "latest" ? days[0] : requestedDay;
  const [query] = useSearchParams();
  const record = catalog.days[day];
  const requested = query.get("version") ?? record?.current;
  const version = record?.versions.find((item) => item.sha256 === requested);
  const result = useJson<Report>(version?.path);

  if (!version) {
    return (
      <div className="overview-status-card error" role="alert">
        没有找到该日期或版本的日报。<Link to="/reports">返回日报档案</Link>
      </div>
    );
  }

  return (
    <Suspense fallback={<div className="overview-status-card" role="status">正在打开日报…</div>}>
      <DailyReportReader catalog={catalog} days={days} day={day} version={version} result={result} />
    </Suspense>
  );
}

export default function DocxPreview() {
  const { pathname } = useLocation();
  // Fetch route code alongside its catalog, while containing failures at the route.
  useEffect(() => {
    const load = pathname === "/" ? loadOverview : pathname === "/reports" ? loadArchive : undefined;
    if (load) void load().catch(() => { /* The local boundary supplies recovery when rendered. */ });
  }, [pathname]);
  const sourceRoute = /^\/feedback-source\/[a-z0-9-]+$/.test(pathname);
  const authRoute = pathname === "/login" || pathname === "/register";
  const workloadRoute = !!useMatch("/workloads/:slug?");
  const groupRoute = /^\/group-mods(?:\/|$)/.test(pathname);
  const topicRoute = /^\/topics(?:\/|$)/.test(pathname);
  const topicDirectoryRoute = /^\/topics\/?$/.test(pathname);
  const feedbackRoute = pathname === "/feedback" && import.meta.env.VITE_WORKBENCH_MODE === "enabled";
  const result = useJson<Catalog>(sourceRoute || authRoute || topicRoute || groupRoute || feedbackRoute || workloadRoute ? undefined : "catalog.json");
  const catalog = result?.data;
  const days = useMemo(
    () => (catalog?.schemaVersion === 1 ? Object.keys(catalog.days).sort().reverse() : []),
    [catalog],
  );
  const research = useMatch("/research");
  const workbenchRoute = !!research || pathname === "/research/admin" || pathname === "/research/archives";
  const overview = pathname === "/";
  const flow = useJson<FlowIndex>(overview ? "flow-index.json" : undefined);
  const needsTopicIndex = topicRoute && (!topicDirectoryRoute || import.meta.env.DEV);
  const topics = useJson<TopicIndex>(needsTopicIndex ? "topics.json" : undefined);

  return (
    <SiteLayout catalog={catalog} days={days} wide={overview || workbenchRoute || workloadRoute}>
      {sourceRoute ? <Suspense fallback={<p role="status">正在打开固定版本…</p>}><Routes><Route path="/feedback-source/:id" element={<PinnedPublicPage/>}/></Routes></Suspense> : authRoute ? (
        <Suspense fallback={<div className="overview-status-card" role="status">正在打开登录页面…</div>}>
          <Routes><Route path="/login" element={<AuthLoginPage />} /><Route path="/register" element={<AuthRegisterPage />} /></Routes>
        </Suspense>
      ) : feedbackRoute ? (
        <Suspense fallback={<p role="status">正在打开反馈…</p>}><ContentFeedback /></Suspense>
      ) : workloadRoute ? (
        <Suspense fallback={<div role="status">正在打开负载分析…</div>}>
          <Routes><Route path="/workloads/:slug?" element={<WorkloadAnalysis />} /></Routes>
        </Suspense>
      ) : groupRoute ? (
        <Suspense fallback={<div className="overview-status-card" role="status">正在打开组内 MOD…</div>}><Routes><Route path="/group-mods/*" element={<GroupMods />} /></Routes></Suspense>
      ) : pathname === "/contributors" ? (
        <Suspense fallback={<div className="overview-status-card" role="status">正在打开贡献者页面…</div>}>
          <Contributors />
        </Suspense>
      ) : workbenchRoute ? (
        <Suspense fallback={<div className="overview-status-card" role="status">正在打开研究查询…</div>}>
          <ResearchQuery />
        </Suspense>
      ) : topicRoute ? (
        <Suspense fallback={<div className="overview-status-card" role="status">正在打开专题…</div>}>
          <AsyncLoadBoundary key={topicDirectoryRoute ? "topic-directory" : "topic-detail"} fallback={<PageLoadError />}>
            {topicDirectoryRoute ? <TopicDirectoryRoute index={topics?.data} error={topics?.error} /> :
              <Routes><Route path="/topics/:topicId" element={<TopicPages index={topics?.data} error={topics?.error} />} /></Routes>}
          </AsyncLoadBoundary>
        </Suspense>
      ) : result?.error ? (
        <div className="overview-status-card error" role="alert">
          {localReports ? "请先导入本地日报。" : "日报目录加载失败。"}
          {result.error}
        </div>
      ) : !catalog ? (
        <div className="overview-status-card" role="status">
          正在加载日报索引…
        </div>
      ) : !days.length ? (
        <div className="overview-status-card error" role="alert">
          索引为空或版本不支持。
        </div>
      ) : (
        <Suspense fallback={<div className="overview-status-card" role="status">正在打开页面…</div>}>
          <Routes>
            <Route path="/" element={<AsyncLoadBoundary key="overview" fallback={<PageLoadError />}><OverviewPage catalog={catalog} days={days} result={flow} /></AsyncLoadBoundary>} />
            <Route path="/reports" element={<AsyncLoadBoundary key="archive" fallback={<PageLoadError />}><ArchivePage catalog={catalog} days={days} /></AsyncLoadBoundary>} />
            <Route path="/reports/:day" element={<ReaderRoute catalog={catalog} days={days} />} />
            <Route
              path="*"
              element={
                <div className="overview-status-card">
                  页面不存在。<Link to="/reports">查看历史日报</Link>
                </div>
              }
            />
          </Routes>
        </Suspense>
      )}
      {!sourceRoute && !authRoute && !workbenchRoute && !feedbackRoute && (import.meta.env.VITE_WORKBENCH_MODE === "enabled" || import.meta.env.VITE_PUBLIC_SELECTION_PREVIEW === "true" || import.meta.env.VITE_WORKBENCH_ORIGIN) && <Suspense fallback={null}><PageContentFeedback /></Suspense>}
    </SiteLayout>
  );
}
