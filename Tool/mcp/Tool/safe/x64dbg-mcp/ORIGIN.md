# x64dbg MCP 插件（随仓库分发）

- 文件：`x64dbg-MCP-Server.dp64`（2,242,048 字节，x64）
- 形态：x64dbg 原生插件（进程内起 MCP Streamable HTTP 服务），**无需 Python/.NET/npx**
- 版本：MCP Server 1.5（`initialize` 返回 `x64dbg-MCP Server 1.5`）
- 来源：社区 Zig 原生插件（同类项目 duty1g / itshamzabendelladj / moses-y，MIT），本文件取自本机 `D:\Tools\x64dbg\release\x64\plugins\` 的已装副本
- 部署：安装器检测到 `x64dbg` 目录后复制到 `<x64dbg>/release/x64/plugins/`，并按需写 `mcp_config.json`
  （`IpAddress=127.0.0.1`、`Port=9094`、`AutoStart=true`、`AuthToken=<随机>`）
- 连接：由 `Tool/scripts/x64dbg_mcp_proxy.py` 以 stdio 代理转发，token 从 `mcp_config.json` 读取，不依赖环境变量
- x32 版本：本仓库只带 x64 插件；x32 目标请在同类插件仓库取 `dp32` 后放进 `release/x32/plugins/`
- 本机若已有同名插件，安装器**不覆盖**（保留你的版本）
