// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { MessageMarkdown } from "../src/MessageMarkdown";

afterEach(cleanup);

it("renders the headings, table and shell example used in conversion replies", () => {
  const { container } = render(
    <MessageMarkdown>{`## 当前状态

**实验通过**，使用 \`FORMAT_WAV\`。

| 环节 | 块 |
|---|---|
| 读取 | File Source |
| 写出 | Wav File Sink |

1. 查看结果
   - 核对声道
2. 完成交付

> 采样率为 16000 Hz。

\`\`\`bash
python3 flowgraph.py --output output.wav
\`\`\`
`}</MessageMarkdown>,
  );
  expect(
    screen.getByRole("heading", { name: "当前状态", level: 2 }),
  ).toBeTruthy();
  expect(container.querySelector("strong")?.textContent).toBe("实验通过");
  expect(container.querySelector("p code")?.textContent).toBe("FORMAT_WAV");
  expect(screen.getByRole("table").querySelectorAll("tbody tr")).toHaveLength(
    2,
  );
  expect(screen.getByRole("columnheader", { name: "环节" })).toBeTruthy();
  expect(container.querySelector("ol > li ul > li")?.textContent).toBe(
    "核对声道",
  );
  expect(container.querySelector("blockquote")?.textContent).toContain(
    "16000 Hz",
  );
  expect(container.querySelector("pre code.language-bash")?.textContent).toBe(
    "python3 flowgraph.py --output output.wav\n",
  );
});

it("supports GFM task lists, strikethrough and links", () => {
  const { container } = render(
    <MessageMarkdown>{`- [x] 原图审核
- [ ] 完整实验审核

~~旧结论~~ [参考资料](https://example.org/reference)
`}</MessageMarkdown>,
  );
  const boxes = screen.getAllByRole("checkbox") as HTMLInputElement[];
  expect(boxes.map((box) => box.checked)).toEqual([true, false]);
  expect(boxes.every((box) => box.disabled)).toBe(true);
  expect(container.querySelector("del")?.textContent).toBe("旧结论");
  const link = screen.getByRole("link", { name: "参考资料" });
  expect(link.getAttribute("href")).toBe("https://example.org/reference");
  expect(link.getAttribute("rel")).toBe("noopener noreferrer");
});

it("updates incomplete streaming Markdown without losing code or following blocks", () => {
  const start = "### 生成中\n\n```python\nprint('ready')";
  const view = render(<MessageMarkdown>{start}</MessageMarkdown>);
  expect(view.container.querySelector("pre code")?.textContent).toContain(
    "print('ready')",
  );
  view.rerender(
    <MessageMarkdown>{start + "\n```\n\n**完成**"}</MessageMarkdown>,
  );
  expect(screen.getByRole("heading", { name: "生成中" })).toBeTruthy();
  expect(view.container.querySelector("strong")?.textContent).toBe("完成");
  expect(view.container.querySelector("pre")?.textContent).not.toContain(
    "完成",
  );
});

it("does not execute raw HTML or publish executable Markdown URLs", () => {
  const { container } = render(
    <MessageMarkdown>{`<script>window.injected = true</script>

<img src=x onerror="alert(1)">

[unsafe](javascript:alert%281%29) [data](data:text/html,unsafe)

\`\`\`html
<script>example only</script>
\`\`\`
`}</MessageMarkdown>,
  );
  expect(container.querySelector("script, img, iframe")).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByText("unsafe")).toBeTruthy();
  expect(screen.getByText("data")).toBeTruthy();
  expect(container.querySelector("pre code")?.textContent).toBe(
    "<script>example only</script>\n",
  );
});
