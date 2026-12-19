import { Suspense } from "react";
import { ScheduleView } from "@/components/schedule-view";

export default function SchedulePage() {
  // ScheduleView 读取 ?job= 定位任务，Next 静态导出要求 useSearchParams 包在 Suspense 内
  return (
    <Suspense fallback={null}>
      <ScheduleView />
    </Suspense>
  );
}
