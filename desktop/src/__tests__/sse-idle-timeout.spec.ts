import { describe, expect, it } from "vitest";
import * as desktop from "../lib/api-chat";
import * as web from "../../../web/lib/api-chat";

for (const [name, api] of [["Web", web], ["Desktop", desktop]] as const) {
  describe(`${name} parseSSE idle timeout`, () => {
    it("parses data events and keepalive comments normally", async () => {
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(
            new TextEncoder().encode(
              ": keepalive\n\nid: 7\ndata: {\"content\":\"hi\",\"event_id\":7}\n\n"
            )
          );
          controller.enqueue(
            new TextEncoder().encode("data: {\"done\":true}\n\n")
          );
          controller.close();
        },
      });
      const chunks = [];
      for await (const c of api.parseSSE(new Response(body), 1000)) chunks.push(c);
      expect(chunks[0].content).toBe("hi");
      expect(chunks[0].event_id).toBe(7);
      expect(chunks[1].done).toBe(true);
    });

    it("throws SSE connection dropped when no bytes arrive within the idle window", async () => {
      // A reader that never resolves simulates a half-dead socket.
      const body = new ReadableStream<Uint8Array>({
        start() {
          /* never enqueue/close */
        },
      });
      const gen = api.parseSSE(new Response(body), 30);
      await expect(gen.next()).rejects.toThrow(/SSE connection dropped/);
    });

    it("resets the idle timer after each chunk so slow-but-alive streams survive", async () => {
      let enqueueSecond: (c: Uint8Array) => void = () => {};
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(
            new TextEncoder().encode("data: {\"content\":\"first\"}\n\n")
          );
          enqueueSecond = (c) => controller.enqueue(c);
        },
      });
      const gen = api.parseSSE(new Response(body), 120);
      const first = await gen.next();
      expect(first.value.content).toBe("first");
      // Two gaps each shorter than the idle window; the timer must reset per read.
      await new Promise((r) => setTimeout(r, 70));
      enqueueSecond(new TextEncoder().encode("data: {\"content\":\"second\"}\n\n"));
      const second = await gen.next();
      expect(second.value.content).toBe("second");
      await new Promise((r) => setTimeout(r, 70));
      enqueueSecond(new TextEncoder().encode("data: {\"done\":true}\n\n"));
      const third = await gen.next();
      expect(third.value.done).toBe(true);
    });
  });
}
