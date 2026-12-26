import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import {
  Avatar,
  AvatarBadge,
  AvatarFallback,
  AvatarGroup,
  AvatarGroupCount,
  AvatarImage,
} from "@ethan/shared/ui/avatar";

afterEach(cleanup);

describe("Prism Avatar 兼容层", () => {
  it("保留 size、data-slot、图片组件和兜底内容", () => {
    render(
      <Avatar size="sm">
        <AvatarImage src="/avatar.png" alt="头像" />
        <AvatarFallback>小</AvatarFallback>
      </Avatar>,
    );

    const root = document.querySelector("[data-slot='avatar']") as HTMLElement;
    expect(root).not.toBeNull();
    expect(root).toHaveAttribute("data-size", "sm");
    expect(root.className).toContain("size-6");
    expect(screen.getByText("小")).toBeTruthy();
  });

  it("保留 Group、Badge、Count 扩展导出和结构", () => {
    render(
      <AvatarGroup>
        <Avatar>
          <AvatarFallback>A</AvatarFallback>
        </Avatar>
        <AvatarBadge />
        <AvatarGroupCount>+2</AvatarGroupCount>
      </AvatarGroup>,
    );

    expect(document.querySelector("[data-slot='avatar-group']")).toBeTruthy();
    expect(document.querySelector("[data-slot='avatar-badge']")).toBeTruthy();
    expect(screen.getByText("+2")).toHaveAttribute("data-slot", "avatar-group-count");
  });
});
