import * as React from "react"
import {
  ScrollArea as PrismScrollArea,
  ScrollBar as PrismScrollBar,
  type ScrollAreaProps,
  type ScrollAreaReachEdgeHandler,
  type ScrollAreaReachEdgeInfo,
  type ScrollBarProps,
} from "@llm011/prism-ui/react/scroll-area"

import { cn } from "../lib/utils"

const ScrollAreaBase = React.forwardRef<HTMLDivElement, ScrollAreaProps>(
  function ScrollArea({ className, ...props }, ref) {
    return (
      <PrismScrollArea
        ref={ref}
        data-slot="scroll-area"
        className={
          typeof className === "function"
            ? (state) => cn("eth-scroll-area", className(state))
            : cn("eth-scroll-area", className)
        }
        {...props}
      />
    )
  }
)

const ScrollArea = Object.assign(ScrollAreaBase, {
  Root: PrismScrollArea.Root,
  Viewport: PrismScrollArea.Viewport,
  Scrollbar: PrismScrollArea.Scrollbar,
  Thumb: PrismScrollArea.Thumb,
  Corner: PrismScrollArea.Corner,
  Content: PrismScrollArea.Content,
})

const ScrollBar = React.forwardRef<HTMLDivElement, ScrollBarProps>(
  function ScrollBar({ className, ...props }, ref) {
    return (
      <PrismScrollBar
        ref={ref}
        data-slot="scroll-area-scrollbar"
        className={
          typeof className === "function"
            ? (state) => cn(className(state))
            : cn(className)
        }
        {...props}
      />
    )
  }
)

export { ScrollArea, ScrollBar }
export type {
  ScrollAreaProps,
  ScrollBarProps,
  ScrollAreaReachEdgeInfo,
  ScrollAreaReachEdgeHandler,
}
