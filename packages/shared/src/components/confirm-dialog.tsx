import * as React from "react"
import { AlertDialog as PrismAlertDialog } from "@llm011/prism-ui/react/alert-dialog"

import { Button } from "../ui/button"

interface ConfirmDialogProps {
  open: boolean
  title?: string
  description: string
  confirmLabel?: string
  cancelLabel?: string
  destructive?: boolean
  onConfirm: () => void
  onCancel: () => void
}

export function ConfirmDialog({
  open,
  title = "确认操作",
  description,
  confirmLabel = "确认",
  cancelLabel = "取消",
  destructive = true,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const [container, setContainer] = React.useState<HTMLDivElement | null>(null)
  const cancelRef = React.useRef(onCancel)
  cancelRef.current = onCancel

  React.useEffect(() => {
    const el = document.createElement("div")
    el.dataset.ethanAlertPortal = ""
    document.body.appendChild(el)
    setContainer(el)
    return () => {
      el.remove()
    }
  }, [])

  React.useEffect(() => {
    if (!container) return
    const handleClick = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null
      // Base UI AlertDialog 默认禁用遮罩点击关闭；Ethan 旧 Dialog 支持点击遮罩取消，
      // 在 Portal 容器内补回这个交互，同时不影响内容区点击。
      if (target?.classList.contains("prism-dialog-backdrop")) {
        cancelRef.current()
      }
    }
    container.addEventListener("click", handleClick)
    return () => container.removeEventListener("click", handleClick)
  }, [container])

  React.useEffect(() => {
    if (!container || !open) return
    const apply = () => {
      const popup = container.querySelector<HTMLElement>(".prism-alert-dialog")
      if (popup) {
        popup.classList.add("eth-alert-dialog")
        popup.dataset.slot = "dialog-content"
      }
    }
    apply()
    const observer = new MutationObserver(apply)
    observer.observe(container, { childList: true, subtree: true })
    return () => observer.disconnect()
  }, [container, open])

  return (
    <PrismAlertDialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) onCancel()
      }}
    >
      <PrismAlertDialog.Content
        container={container ?? undefined}
        title={title}
        description={description}
        tone={destructive ? "danger" : "default"}
        footer={
          <>
            <Button variant="outline" onClick={onCancel}>
              {cancelLabel}
            </Button>
            <Button
              variant={destructive ? "destructive" : "default"}
              onClick={onConfirm}
            >
              {confirmLabel}
            </Button>
          </>
        }
      />
    </PrismAlertDialog>
  )
}
