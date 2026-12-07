# 科研工作台 v1 对比截图

全部图片来自本地 `#/research`，使用虚构的项目、对话和演示账号；没有访问真实私人数据，也没有使用真实 Cookie。`before` 为本分支改动前的界面，`after` 为按信息架构 v1 调整后的界面。

| 视口 | 改动前 | 改动后 |
| --- | --- | --- |
| 1440 × 900 浅色 | [before-1440-light.png](before-1440-light.png) | [after-1440-light.png](after-1440-light.png) |
| 1440 × 900 深色 | [before-1440-dark.png](before-1440-dark.png) | [after-1440-dark.png](after-1440-dark.png) |
| 1280 × 800 | [before-1280.png](before-1280.png) | [after-1280.png](after-1280.png) |
| 1024 × 768 | [before-1024.png](before-1024.png) | [after-1024.png](after-1024.png) |
| 390 × 844 | [before-390-mobile.png](before-390-mobile.png) | [after-390-mobile.png](after-390-mobile.png) |

截图脚本：[research-ui-polish.capture.mjs](../../../src/pages/research-ui-polish.capture.mjs)。在安装了 Edge 的 Windows 上，使用独立目录安装 Playwright，将 `RESEARCH_UI_PLAYWRIGHT_PATH` 指向其模块目录；以 `VITE_WORKBENCH_MODE=enabled` 启动本地 Vite 后执行脚本并传入 `after`。该脚本不被应用入口导入，也不进入产品构建。

`after-checks.json` 记录浏览器实际检查结果：页面无水平或垂直溢出、工作区宽度、报告栏默认状态、主按钮文字对比度，以及示例填充、报告栏切换、侧栏折叠、项目菜单和删除确认。测试浏览器使用洛杉矶时区，界面日期仍显式按北京时间显示。

本 PR 仅用于评审，不发布、不合并。上线需另行确认。
