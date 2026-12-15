# taskctl 命令参考

所有命令统一通过环境变量 `TASKHUB_DIR` 指向任务库目录：

```bash
python3 "$TASKHUB_DIR/taskctl" <子命令> [参数...]
```

PowerShell 等价写法：

```powershell
python "$env:TASKHUB_DIR/taskctl" <子命令> [参数...]
```

## 新建任务

```bash
# 快速新建并自动挂前置
python3 "$TASKHUB_DIR/taskctl" add "任务标题" --project <项目名> --auto-dep

# 查看候选依赖与依据（只读）
python3 "$TASKHUB_DIR/taskctl" deps-suggest "任务标题" --project <项目名>

# 确认后创建并显式指定前置
python3 "$TASKHUB_DIR/taskctl" add "任务标题" --project <项目名> --dep PRJ-06

# 带时间组件创建
python3 "$TASKHUB_DIR/taskctl" add "撰写结题报告" --track paper --due 2026-10-31 --pri 1
python3 "$TASKHUB_DIR/taskctl" add "基建迁移" --track infra --schedule "2026-10-01 ~ 2026-10-07"
```

## 编辑任务

```bash
# 综合字段编辑
python3 "$TASKHUB_DIR/taskctl" set <ID> --title "新标题" --pri 1
python3 "$TASKHUB_DIR/taskctl" set <ID> --due 2026-10-15 --schedule "2026-10-08 ~ 2026-10-14"
python3 "$TASKHUB_DIR/taskctl" set <ID> --tag "核心,前端" --note "需要协同后端接口联调"

# 关联外部链接
python3 "$TASKHUB_DIR/taskctl" link <ID> "https://github.com/owner/repo/issues/42"
python3 "$TASKHUB_DIR/taskctl" link <ID>
python3 "$TASKHUB_DIR/taskctl" link <ID> --rm

# 重置或智能补充前置依赖
python3 "$TASKHUB_DIR/taskctl" set <ID> --dep "PRJ-02, PRJ-03(soft)"
python3 "$TASKHUB_DIR/taskctl" set <ID> --auto-dep

# 依赖增量微调
python3 "$TASKHUB_DIR/taskctl" dep <ID> --add <UPSTREAM_ID> [--soft]
python3 "$TASKHUB_DIR/taskctl" dep <ID> --rm <UPSTREAM_ID>

# 查看已有任务的智能依赖建议
python3 "$TASKHUB_DIR/taskctl" deps-suggest <ID>

# 跨领域移动
python3 "$TASKHUB_DIR/taskctl" move <ID> <new_track>
```

## 查询与推进

```bash
# 就绪任务
python3 "$TASKHUB_DIR/taskctl" ready

# 任务清单
python3 "$TASKHUB_DIR/taskctl" ls
python3 "$TASKHUB_DIR/taskctl" ls --project soul-spark
python3 "$TASKHUB_DIR/taskctl" ls --status doing

# 任务详情
python3 "$TASKHUB_DIR/taskctl" show <TASK_ID>

# 按平台归属查链接任务
python3 "$TASKHUB_DIR/taskctl" links
python3 "$TASKHUB_DIR/taskctl" links --platform github

# 状态推进
python3 "$TASKHUB_DIR/taskctl" start <ID>
python3 "$TASKHUB_DIR/taskctl" done <ID>
python3 "$TASKHUB_DIR/taskctl" wait <ID> "等待外部条件"
python3 "$TASKHUB_DIR/taskctl" progress <ID> 2 --unit 篇
python3 "$TASKHUB_DIR/taskctl" comment <ID> "进展备注"
```

## 体检、看板与导出

```bash
python3 "$TASKHUB_DIR/taskctl" verify
python3 "$TASKHUB_DIR/taskctl" board
python3 "$TASKHUB_DIR/taskctl" export --format advisor --days 7
```

## 看板可视化编辑

运行 `taskctl serve` 启动本地写回桥后，在浏览器看板中点击任意任务节点，右侧面板提供完整表单供可视化修改并实时回写。
