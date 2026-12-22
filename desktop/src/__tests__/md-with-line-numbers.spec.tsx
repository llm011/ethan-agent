import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MarkdownWithLineNumbers } from "@ethan/shared/components/md-with-line-numbers";

afterEach(cleanup);

function rows(container: HTMLElement) {
  return Array.from(container.querySelectorAll<HTMLElement>("[data-line]"));
}

function texts(container: HTMLElement) {
  return rows(container).map((el) => {
    const gutter = el.querySelector("span");
    return {
      no: gutter?.textContent,
      text: el.textContent?.slice(gutter?.textContent?.length ?? 0) ?? "",
    };
  });
}

describe("MarkdownWithLineNumbers", () => {
  it("numbers every source line including blank lines and preserves line order", () => {
    const content = ["# 标题", "", "第一段", "第二行软换行", "", "最后一行"].join("\n");
    const { container } = render(<MarkdownWithLineNumbers content={content} />);
    const got = rows(container);
    expect(got).toHaveLength(6);
    expect(got.map((el) => el.getAttribute("data-line"))).toEqual(["1", "2", "3", "4", "5", "6"]);
    expect(got[0].textContent).toContain("标题");
    // 两行源文本不会被合并成一段
    expect(got[2].textContent).toContain("第一段");
    expect(got[3].textContent).toContain("第二行软换行");
    // 空行仍然有行号和占位符
    expect(got[1].textContent).toBe("2\u00A0");
    expect(got[4].textContent).toBe("5\u00A0");
  });

  it("supports startLine offset", () => {
    const { container } = render(<MarkdownWithLineNumbers content={"a\nb"} startLine={10} />);
    const got = rows(container);
    expect(got.map((el) => el.getAttribute("data-line"))).toEqual(["10", "11"]);
    expect(got[0].textContent).toMatch(/^10a$/);
    expect(got[1].textContent).toMatch(/^11b$/);
  });

  it("renders inline markdown and styles headings without dropping lines", () => {
    const content = "## 标题 **加粗**\n普通 `code` 和 [链接](https://example.com)";
    const { container } = render(<MarkdownWithLineNumbers content={content} />);
    const got = rows(container);
    expect(got).toHaveLength(2);
    expect(got[0].textContent).toBe("1标题 加粗");
    expect(got[0].querySelector("strong")).toHaveTextContent("加粗");
    expect(got[1].querySelector("code")).toHaveTextContent("code");
    const link = got[1].querySelector("a");
    expect(link).toHaveAttribute("href", "https://example.com");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("numbers table header, separator and every data row", () => {
    const content = ["| 名称 | 数量 |", "| --- | ---: |", "| 苹果 | 2 |", "| 香蕉 | 3 |"].join("\n");
    const { container } = render(<MarkdownWithLineNumbers content={content} />);
    const got = rows(container);
    expect(got).toHaveLength(4);
    expect(got.map((el) => el.getAttribute("data-line"))).toEqual(["1", "2", "3", "4"]);
    const all = texts(container.parentElement as HTMLElement);
    expect(all.map((r) => r.text)).toEqual(["| 名称 | 数量 |", "| --- | ---: |", "| 苹果 | 2 |", "| 香蕉 | 3 |"]);
  });

  it("styles blockquote and list rows while keeping each source line", () => {
    const content = ["> 引用第一行", "> 引用第二行", "", "- 项目一", "  - 子项目", "1. 有序"].join("\n");
    const { container } = render(<MarkdownWithLineNumbers content={content} />);
    const got = rows(container);
    expect(got).toHaveLength(6);
    expect(got[0].textContent).toContain("引用第一行");
    expect(got[0].querySelector("blockquote, span.border-l-2")).not.toBeNull();
    expect(got[3].textContent).toContain("- ");
    expect(got[4].textContent).toContain("子项目");
    expect(got[5].textContent).toContain("1. ");
  });

  it("keeps single tilde as text and renders double tilde as strikethrough", () => {
    const content = "只挑 1~2 和 10~20 次，~~删除~~";
    const { container } = render(<MarkdownWithLineNumbers content={content} />);
    expect(container.querySelector("del")).toHaveTextContent("删除");
    const row = rows(container)[0];
    expect(row.textContent).toContain("1~2 和 10~20");
    expect(row.querySelectorAll("del")).toHaveLength(1);
  });

  it("downgrades unsafe links and never injects raw html", () => {
    const content = "[危险](javascript:alert(1)) [安全](mailto:a@b.com) <script>alert(1)</script>";
    const { container } = render(<MarkdownWithLineNumbers content={content} />);
    expect(container.querySelector("a[href^='javascript']")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("a[href='mailto:a@b.com']")).not.toBeNull();
    expect(container.textContent).toContain("<script>alert(1)</script>");
    expect(container.textContent).toContain("[危险](javascript:alert(1))");
  });

  it("renders fenced code lines literally with line numbers", () => {
    const content = ["```ts", "const a = **not bold**;", "```"].join("\n");
    const { container } = render(<MarkdownWithLineNumbers content={content} />);
    const got = rows(container);
    expect(got).toHaveLength(3);
    expect(got[1].textContent).toContain("const a = **not bold**;");
    expect(got[1].querySelector("strong")).toBeNull();
    expect(container.querySelector("pre")).toBeNull();
  });

  it("normalizes CRLF so inline markdown still renders", () => {
    const content = "# 标题\r\n\r\n**加粗** `code`\r\n";
    const { container } = render(<MarkdownWithLineNumbers content={content} />);
    const got = rows(container);
    expect(got).toHaveLength(4);
    expect(got[0].textContent).toBe("1标题");
    expect(got[2].querySelector("strong")).toHaveTextContent("加粗");
    expect(got[2].querySelector("code")).toHaveTextContent("code");
  });

  it("renders inline <br> as a line break and keeps other html literal", () => {
    const content = "| 名称 | 说明 |\n| --- | --- |\n| A<br>B | `<tag>` |";
    const { container } = render(<MarkdownWithLineNumbers content={content} />);
    const got = rows(container);
    expect(got).toHaveLength(3);
    expect(got[2].querySelector("br")).not.toBeNull();
    expect(got[2].textContent).not.toContain("<br>");
    expect(container.querySelector("tag")).toBeNull();
    expect(container.textContent).toContain("<tag>");
  });
});
