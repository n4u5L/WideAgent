# Web 工程约定

以下路径均相对于 `web/`。技术栈为 TypeScript、Solid.js、SCSS 和 Vite。
后端尚未设计。Web 展示组件应独立于连接方式和通信协议。

## 依赖管理

- `web/` 是独立的 npm 工程。在此目录执行 npm 命令，统一维护 `package.json`、`package-lock.json` 和 `tsconfig.json`。
- 正式代码和临时预览共用 `node_modules/`。不要为预览另建 npm 工程，也不要在 TypeScript 配置中硬编码依赖的安装路径。
- 保持 `node_modules/`、`.preview/` 和 `dist/` 由 Git 忽略。

## 组件与预览

- 正式组件放在 `src/components/<组件名>/`，组件源码、类型和样式放在一起。
- 仅用于预览组件效果的 HTML、挂载入口、模拟数据、演示资源和专用配置放在 `.preview/`。预览直接导入正式组件，不复制组件实现。
- `src/` 不得依赖 `.preview/`。删除整个预览目录后，正式源码仍应能独立通过类型检查。

## 验证与清理

- 修改正式源码后运行 `npm run typecheck`。需要查看界面时，通过 `npm run dev` 启动本地预览。
- 开发期间的一次性测试放在 `.preview/` 下。验证完成后，清理本次创建的临时测试脚本、配置、报告、截图、构建产物及仅供这些测试使用的依赖。保留已有文件和可复用的预览。
