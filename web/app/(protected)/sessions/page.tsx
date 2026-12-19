"use client";

import { Suspense } from "react";
import { useRouter } from "next/navigation";
import { AllSessionsView } from "@/components/all-sessions-view";

export default function SessionsPage() {
  const router = useRouter();
  return (
    <Suspense fallback={null}>
      <AllSessionsView onSelectSession={(id) => router.push(`/chat/${id}`)} />
    </Suspense>
  );
}
