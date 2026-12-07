import { useEffect } from "react";

export default function WorkloadAnalysis() {
  const href = import.meta.env.BASE_URL + "workloads/index.html";
  useEffect(() => { window.location.replace(href); }, [href]);
  return <p><a href={href}>打开负载分析</a></p>;
}
