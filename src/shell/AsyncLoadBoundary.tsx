import { Component, type ReactNode } from "react";
import { Link } from "react-router-dom";

/** Keep a failed optional section from unmounting the surrounding application. */
export class AsyncLoadBoundary extends Component<{ children: ReactNode; fallback: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() { return this.state.failed ? this.props.fallback : this.props.children; }
}

export function PageLoadError() {
  return <div className="overview-status-card error" role="alert">
    <p>此页面暂时无法打开。</p>
    <p>重新加载前，请先保存未发送的内容。</p>
    <p><Link to="/research">返回研究查询</Link></p>
    <button type="button" onClick={() => window.location.reload()}>重新加载网页</button>
  </div>;
}
