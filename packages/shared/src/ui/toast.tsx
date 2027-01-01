"use client"

import * as React from "react"
import {
  Toast as PrismToast,
  ToastProvider as PrismToastProvider,
  toast as prismToast,
  useToast as usePrismToast,
  type ToastContextValue,
  type ToastFn,
  type ToastOptions,
  type ToastPosition,
  type ToastProviderProps,
  type ToastRecord,
  type ToastVariant,
} from "@llm011/prism-ui/react/toast"

import { cn } from "../lib/utils"

function resolvePrismTheme(): "dark" | "light" {
  if (typeof document === "undefined") return "light"
  return document.documentElement.classList.contains("dark") ? "dark" : "light"
}

function ToastProvider({
  className,
  children,
  ...props
}: ToastProviderProps) {
  const hostRef = React.useRef<HTMLSpanElement | null>(null)

  React.useLayoutEffect(() => {
    const syncTheme = () => {
      const theme = resolvePrismTheme()
      const root = hostRef.current?.parentElement ?? document.body
      const viewports = root.querySelectorAll<HTMLElement>(".prism-toast-viewport")
      for (const viewport of viewports) {
        viewport.dataset.prismTheme = theme
      }
    }

    syncTheme()
    const observer = new MutationObserver(syncTheme)
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["class"],
    })
    return () => observer.disconnect()
  }, [])

  return (
    <>
      <span ref={hostRef} className="hidden" aria-hidden="true" />
      <PrismToastProvider
        className={cn("eth-prism-toast-viewport", className)}
        {...props}
      >
        {children}
      </PrismToastProvider>
    </>
  )
}

const Toast = Object.assign(ToastProvider, {
  Provider: ToastProvider,
  useToast: usePrismToast,
  toast: prismToast,
})

const useToast = usePrismToast
const toast = prismToast

export {
  Toast,
  ToastProvider,
  useToast,
  toast,
  PrismToast,
  type ToastContextValue,
  type ToastFn,
  type ToastOptions,
  type ToastPosition,
  type ToastProviderProps,
  type ToastRecord,
  type ToastVariant,
}
