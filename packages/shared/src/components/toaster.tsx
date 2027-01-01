"use client";

import type { ReactNode } from "react";
import {
  ToastProvider,
  toast as prismToast,
  type ToastOptions,
} from "../ui/toast";

/**
 * 轻量 toast 通知系统（Web / Desktop 共用，底层为 @llm011/prism-ui Toast）。
 *
 * 用法：
 *   在根布局挂载 <Toaster /> 一次；
 *   任意组件里 import { toast } from "@ethan/shared/components/toaster"；
 *   toast.success("已触发"); toast.error("触发失败"); toast.info("提示");
 */

type ToastMethodOptions = Omit<ToastOptions, "title" | "variant">;

export const toast = Object.assign(
  (input: ToastOptions | ReactNode) => prismToast(input),
  {
    success: (msg: ReactNode, options?: ToastMethodOptions) =>
      prismToast.success(msg, options),
    error: (msg: ReactNode, options?: ToastMethodOptions) =>
      prismToast.error(msg, { duration: 5000, ...options }),
    danger: (msg: ReactNode, options?: ToastMethodOptions) =>
      prismToast.danger(msg, { duration: 5000, ...options }),
    warning: (msg: ReactNode, options?: ToastMethodOptions) =>
      prismToast.warning(msg, options),
    info: (msg: ReactNode, options?: ToastMethodOptions) =>
      prismToast.info(msg, options),
    dismiss: (id?: string) =>
      id != null ? prismToast.dismiss(id) : prismToast.dismissAll(),
    dismissAll: () => prismToast.dismissAll(),
  }
);

export function Toaster() {
  return (
    <ToastProvider
      position="top-center"
      maxToasts={3}
      defaultDuration={3500}
      ariaLabel="通知"
      className="eth-toast-viewport"
    />
  );
}
