import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { Badge, badgeVariants } from "@ethan/shared/ui/badge";
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@ethan/shared/ui/card";
import { Separator } from "@ethan/shared/ui/separator";
import {
  Alert,
  AlertDescription,
  AlertTitle,
} from "@ethan/shared/ui/alert";

afterEach(cleanup);

describe("Prism Badge 兼容层（0.2.0）", () => {
  it("默认 variant=default 映射到 Prism primary，并保留 Ethan 的类与 data-slot", () => {
    render(<Badge>新消息</Badge>);
    const el = screen.getByText("新消息");
    expect(el).toHaveAttribute("data-slot", "badge");
    expect(el).toHaveAttribute("data-ethan-variant", "default");
    expect(el).toHaveAttribute("data-variant", "primary");
    expect(el.className).toContain("prism-badge");
    expect(el.className).toContain("prism-root");
    // Ethan 的 cva 填充仍在（layer 外部 utilities 有更高优先级）。
    expect(el.className).toContain("bg-primary");
  });

  it("variant 透传到 data-variant 与 data-ethan-variant，className 合并由 tailwind-merge 去重", () => {
    const { rerender } = render(
      <Badge variant="outline" className="text-[10px] px-1.5 h-4">
        标签
      </Badge>,
    );
    const el = screen.getByText("标签");
    expect(el).toHaveAttribute("data-variant", "outline");
    expect(el).toHaveAttribute("data-ethan-variant", "outline");
    expect(el.className).toContain("text-[10px]");
    expect(el.className).toContain("h-4");
    // tailwind-merge：调用方的 px-1.5 应覆盖 cva 默认 px-2。
    expect(el.className).not.toContain("px-2 ");
    expect(el.className).toContain("px-1.5");

    rerender(<Badge variant="destructive">标签</Badge>);
    expect(el).toHaveAttribute("data-variant", "danger");
    expect(el.className).toContain("bg-destructive/10");
  });

  it("ghost / link 退到 Prism secondary 档位，但仍保留 Ethan 变体类", () => {
    render(
      <>
        <Badge variant="ghost">ghost</Badge>
        <Badge variant="link">link</Badge>
      </>,
    );
    expect(screen.getByText("ghost")).toHaveAttribute("data-variant", "secondary");
    expect(screen.getByText("ghost")).toHaveAttribute("data-ethan-variant", "ghost");
    expect(screen.getByText("link")).toHaveAttribute("data-ethan-variant", "link");
    expect(screen.getByText("link").className).toContain("text-primary");
  });

  it("render 分支保留 Base UI useRender 能力，并仍带 prism-badge 基线", () => {
    render(
      <Badge
        variant="outline"
        render={<a href="/sessions" />}
        className="hover:underline"
      >
        归档
      </Badge>,
    );
    const link = screen.getByRole("link", { name: "归档" });
    expect(link).toHaveAttribute("data-slot", "badge");
    expect(link).toHaveAttribute("data-variant", "outline");
    expect(link.className).toContain("prism-badge");
  });

  it("badgeVariants 仍可独立调用（业务里有直接拼类名的地方）", () => {
    expect(badgeVariants({ variant: "secondary" })).toContain("bg-secondary");
    expect(badgeVariants()).toContain("bg-primary");
  });
});

describe("Prism Card 兼容层（0.2.0）", () => {
  it("Card 走 Prism Card 根节点，保留 size、data-slot 与 Ethan 类", () => {
    render(<Card data-testid="card">内容</Card>);
    const card = screen.getByTestId("card");
    expect(card).toHaveAttribute("data-slot", "card");
    expect(card).toHaveAttribute("data-size", "default");
    expect(card.className).toContain("prism-card");
    expect(card.className).toContain("prism-root");
    // edge 关闭：不应出现 prism-edge 伪元素折射边。
    expect(card.className).not.toContain("prism-edge");
    expect(card.className).toContain("bg-card");
  });

  it("size=sm 写 data-size 并换用更小的 spacing 变量", () => {
    render(<Card size="sm" data-testid="card" />);
    const card = screen.getByTestId("card");
    expect(card).toHaveAttribute("data-size", "sm");
    expect(card.className).toContain("data-[size=sm]");
  });

  it("Header/Title/Description/Content/Footer/Action 全部保留 data-slot 与 Prism 类", () => {
    render(
      <Card>
        <CardHeader>
          <CardTitle>标题</CardTitle>
          <CardDescription>描述</CardDescription>
          <CardAction>动作</CardAction>
        </CardHeader>
        <CardContent>正文</CardContent>
        <CardFooter>底部</CardFooter>
      </Card>,
    );

    const header = document.querySelector("[data-slot='card-header']") as HTMLElement;
    const title = document.querySelector("[data-slot='card-title']") as HTMLElement;
    const description = document.querySelector("[data-slot='card-description']") as HTMLElement;
    const content = document.querySelector("[data-slot='card-content']") as HTMLElement;
    const footer = document.querySelector("[data-slot='card-footer']") as HTMLElement;
    const action = document.querySelector("[data-slot='card-action']") as HTMLElement;

    expect(header.className).toContain("prism-card__header");
    expect(title.className).toContain("prism-card__title");
    expect(description.className).toContain("prism-card__description");
    expect(content.className).toContain("prism-card__content");
    expect(footer.className).toContain("prism-card__footer");
    expect(action).toBeTruthy();
    expect(screen.getByText("标题").tagName).toBe("H3");
    expect(screen.getByText("描述").tagName).toBe("P");
  });

  it("调用方传 p-0 / p-4 时 tailwind-merge 让业务类生效", () => {
    render(
      <Card className="p-4" data-testid="card">
        <CardContent className="p-0">无内边距</CardContent>
      </Card>,
    );
    const card = screen.getByTestId("card");
    expect(card.className).toContain("p-4");
    expect(card.className).not.toContain("py-(--card-spacing)");
    const content = document.querySelector("[data-slot='card-content']") as HTMLElement;
    expect(content.className).toContain("p-0");
    expect(content.className).not.toContain("px-(--card-spacing)");
  });
});

describe("Prism Separator 兼容层（0.2.0）", () => {
  it("横向默认值、data-slot 与 prism-separator 类", () => {
    render(<Separator data-testid="sep" />);
    const sep = screen.getByTestId("sep");
    expect(sep).toHaveAttribute("data-slot", "separator");
    expect(sep).toHaveAttribute("data-orientation", "horizontal");
    expect(sep.className).toContain("prism-separator");
    expect(sep.className).toContain("bg-border");
    expect(sep.className).toContain("data-horizontal:w-full");
  });

  it("orientation=vertical 与 className 合并（函数形式 className 保留）", () => {
    render(
      <Separator
        orientation="vertical"
        className={(state) => (state.orientation === "vertical" ? "opacity-40" : "")}
        data-testid="sep"
      />,
    );
    const sep = screen.getByTestId("sep");
    expect(sep).toHaveAttribute("data-orientation", "vertical");
    expect(sep.className).toContain("opacity-40");
    expect(sep.className).toContain("data-vertical:w-px");
  });
});

describe("Prism Alert 原语（0.2.0）", () => {
  it("默认 info 变体、role=alert 与复合子组件", () => {
    render(
      <Alert>
        <AlertTitle>提示</AlertTitle>
        <AlertDescription>这是一条提示</AlertDescription>
      </Alert>,
    );
    const alert = screen.getByRole("alert");
    expect(alert).toHaveAttribute("data-slot", "alert");
    expect(alert).toHaveAttribute("data-variant", "info");
    expect(alert.className).toContain("prism-alert");
    expect(screen.getByText("提示").className).toContain("prism-alert__title");
    expect(screen.getByText("这是一条提示").className).toContain("prism-alert__description");
  });

  it("variant 与 className 透传", () => {
    const { rerender } = render(<Alert variant="danger" className="max-w-md">危险</Alert>);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveAttribute("data-variant", "danger");
    expect(alert.className).toContain("max-w-md");

    rerender(<Alert variant="success">成功</Alert>);
    expect(screen.getByRole("alert")).toHaveAttribute("data-variant", "success");
  });
});
