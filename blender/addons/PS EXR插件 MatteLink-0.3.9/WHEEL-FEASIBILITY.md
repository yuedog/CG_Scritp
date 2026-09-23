# 滚轮缩放可行性（仅调研）

数学与现有视图结构支持滚轮缩放：调整共同倍率，并以鼠标位置补偿共同中心即可。旧版 app.js 已有 wheel 监听，本次保持该段原样，没有新增滚轮行为。

现有浏览器模式的真实滚轮操作测试通过。Photoshop 原生 UXP 面板是否可靠接收 wheel/deltaY，尚未在当前宿主中通过真实滚轮输入确认。不能把 dispatchEvent 的合成事件当作原生支持证明。

Adobe 开发者论坛已有开发者在 macOS Photoshop 报告 wheel 不触发：[第一手报告](https://forums.creativeclouddeveloper.com/t/onwheel-doesnt-fire/5694)。该报告较早且针对 macOS，不足以证明 Windows Photoshop 27.9.1 仍有相同限制。Adobe 也要求针对 27.9 UI 后端变动检查事件回调：[官方说明](https://blog.developer.adobe.com/en/publish/2026/06/upcoming-photoshop-ui-changes-test-your-uxp-plugin-now)。

结论：缩放算法可行，原生事件兼容性待真实设备验证；本次交付用按钮提供明确可用的入口。未来可先单独记录原生事件、检查 deltaMode 与默认滚动冲突，再决定是否需要 WebView 等替代架构。本次没有实现替代架构。
