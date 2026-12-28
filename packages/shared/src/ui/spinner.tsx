import * as React from "react"
import { Spinner as PrismSpinner } from "@llm011/prism-ui/react/spinner"

import { cn } from "../lib/utils"

type SpinnerSize = "sm" | "md" | "lg"

interface SpinnerProps extends React.ComponentProps<typeof PrismSpinner> {
  size?: SpinnerSize
}

function Spinner({ size = "md", label = "加载中", className, ...props }: SpinnerProps) {
  return (
    <PrismSpinner
      size={size}
      label={label}
      data-slot="spinner"
      className={cn("eth-spinner", className)}
      {...props}
    />
  )
}

export { Spinner }
