import { afterEach, describe, expect, it, vi } from "vitest";
import {
  discoverLocalGateways,
  fetchLocalGatewayModels,
  LOCAL_GATEWAY_MAX_BYTES,
  LOCAL_GATEWAY_MAX_MODELS,
  LocalGatewayError,
  testLocalGatewayConnection,
  validateAndNormalizeLoopbackUrl,
} from "../localGateway";

describe("localGateway adapter security and parsing", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    vi.useRealTimers();
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it.each(["stream", "arrayBuffer"])("keeps the 3000ms deadline after headers while %s stalls", async (bodyKind) => {
    vi.useFakeTimers();
    let signal: AbortSignal | null | undefined;
    const cancel = vi.fn();
    globalThis.fetch = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      signal = init?.signal;
      if (bodyKind === "stream") {
        return new Response(new ReadableStream({ pull() {}, cancel }), { status: 200 });
      }
      return { ok: true, status: 200, headers: new Headers(), body: null,
        arrayBuffer: () => new Promise<ArrayBuffer>(() => {}) } as Response;
    }) as typeof fetch;
    let outcome: unknown;
    const request = fetchLocalGatewayModels("http://127.0.0.1:3425/v1")
      .then(() => { outcome = "unexpected success"; }, (err) => { outcome = err; });
    await vi.advanceTimersByTimeAsync(2999);
    expect(outcome).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(outcome).toMatchObject({ code: "LOCAL_GATEWAY_TIMEOUT" });
    expect(signal?.aborted).toBe(true);
    await request;
    if (bodyKind === "stream") expect(cancel).toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("keeps caller cancellation active during body reads and cleans listeners on success", async () => {
    vi.useFakeTimers();
    const external = new AbortController();
    const removeListener = vi.spyOn(external.signal, "removeEventListener");
    globalThis.fetch = vi.fn(async () => new Response(JSON.stringify({ data: [{ id: "local" }] }))) as typeof fetch;
    await expect(fetchLocalGatewayModels("http://127.0.0.1:3425/v1", { signal: external.signal }))
      .resolves.toMatchObject({ models: ["local"] });
    expect(removeListener).toHaveBeenCalledWith("abort", expect.any(Function));
    expect(vi.getTimerCount()).toBe(0);

    const cancel = vi.fn();
    globalThis.fetch = vi.fn(async () => new Response(new ReadableStream({ pull() {}, cancel }))) as typeof fetch;
    let outcome: unknown;
    const request = fetchLocalGatewayModels("http://127.0.0.1:3425/v1", { signal: external.signal })
      .catch((err) => { outcome = err; });
    await vi.advanceTimersByTimeAsync(0);
    external.abort();
    await vi.advanceTimersByTimeAsync(0);
    expect(outcome).toMatchObject({ code: "LOCAL_GATEWAY_TIMEOUT" });
    await request;
    expect(cancel).toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("strictly validates loopback URLs and explicit ports from raw authority", () => {
    expect(validateAndNormalizeLoopbackUrl("http://localhost:80/v1/")).toBe("http://localhost:80/v1");
    expect(validateAndNormalizeLoopbackUrl("https://localhost:443/v1")).toBe("https://localhost:443/v1");
    expect(validateAndNormalizeLoopbackUrl("http://127.0.0.1:11434/v1/")).toBe("http://127.0.0.1:11434/v1");
    expect(validateAndNormalizeLoopbackUrl("http://[::1]:1234/v1")).toBe("http://[::1]:1234/v1");

    const invalidCases = [
      "",
      "http://localhost/v1",
      "https://[::1]/v1",
      "http://127.0.0.1/v1",
      "http://127.0.0.1:0/v1",
      "http://127.0.0.1:65536/v1",
      "http://user:pass@127.0.0.1:11434/v1",
      "http://127.0.0.1:11434/v1?foo=bar",
      "http://127.0.0.1:11434/v1#frag",
      "http://192.168.1.10:11434/v1",
      "http://example.com:80/v1",
      "ftp://127.0.0.1:11434/v1",
    ];
    for (const url of invalidCases) {
      expect(() => validateAndNormalizeLoopbackUrl(url)).toThrow(LocalGatewayError);
      try {
        validateAndNormalizeLoopbackUrl(url);
      } catch (err) {
        expect((err as LocalGatewayError).code).toBe("INVALID_LOOPBACK_URL");
      }
    }
  });

  it("blocks mixed-content http loopback when page is https", () => {
    const origLocation = window.location;
    Object.defineProperty(window, "location", {
      value: { ...origLocation, protocol: "https:" },
      configurable: true,
    });
    try {
      expect(() => validateAndNormalizeLoopbackUrl("http://127.0.0.1:3425/v1")).toThrow(
        expect.objectContaining({ code: "MIXED_CONTENT_BLOCKED" }),
      );
    } finally {
      Object.defineProperty(window, "location", {
        value: origLocation,
        configurable: true,
      });
    }
  });

  it("enforces GET, redirect=error, credentials=omit, cache=no-store, and parses OpenAI + Ollama with 200 cap", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const manyModels = Array.from({ length: 210 }, (_, i) => ({
      id: i < 5 ? "dup-model" : `model-${i}`,
    }));

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, init });
      if (url === "http://127.0.0.1:11434/v1/models") {
        return new Response("Not Found", { status: 404 });
      }
      if (url === "http://127.0.0.1:11434/api/tags") {
        return new Response(
          JSON.stringify({
            models: [
              { name: "qwen2.5:7b" },
              { model: "qwen2.5:7b" },
              { model: "llama3.2:latest" },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ data: manyModels }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as never;

    // OpenAI endpoint + dedup + 200 cap + security flags
    const res1 = await fetchLocalGatewayModels("http://127.0.0.1:3425/v1");
    expect(res1.models).toHaveLength(LOCAL_GATEWAY_MAX_MODELS);
    expect(res1.models[0]).toBe("dup-model");
    expect(calls[0].init?.method).toBe("GET");
    expect(calls[0].init?.redirect).toBe("error");
    expect(calls[0].init?.credentials).toBe("omit");
    expect(calls[0].init?.cache).toBe("no-store");

    // Ollama 404 fallback to /api/tags, never /api/pull
    const res2 = await fetchLocalGatewayModels("http://127.0.0.1:11434/v1", { preset: "ollama" });
    expect(res2.endpointUsed).toBe("http://127.0.0.1:11434/api/tags");
    expect(res2.models).toEqual(["qwen2.5:7b", "llama3.2:latest"]);
    expect(calls.some((c) => c.url.includes("/api/pull"))).toBe(false);
  });

  it("enforces streaming byte limit > 1MB even when Content-Length is missing", async () => {
    const chunkA = new Uint8Array(600_000).fill(97);
    const chunkB = new Uint8Array(500_000).fill(98);
    let sent = 0;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (sent === 0) {
          sent = 1;
          controller.enqueue(chunkA);
        } else if (sent === 1) {
          sent = 2;
          controller.enqueue(chunkB);
        } else {
          controller.close();
        }
      },
    });
    expect(chunkA.byteLength + chunkB.byteLength).toBeGreaterThan(LOCAL_GATEWAY_MAX_BYTES);

    globalThis.fetch = vi.fn(async () => new Response(stream, { status: 200 })) as never;

    await expect(fetchLocalGatewayModels("http://127.0.0.1:3425/v1")).rejects.toMatchObject({
      code: "LOCAL_GATEWAY_INVALID_RESPONSE",
    });
  });

  it("maps timeout, CORS/network error, HTTP error, and missing model accurately", async () => {
    // 1. Timeout
    globalThis.fetch = vi.fn(
      (_url: RequestInfo | URL, init?: RequestInit) =>
        new Promise((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            const e = new Error("Aborted");
            e.name = "AbortError";
            reject(e);
          });
        }),
    ) as never;
    await expect(
      fetchLocalGatewayModels("http://127.0.0.1:3425/v1", { timeoutMs: 25 }),
    ).rejects.toMatchObject({ code: "LOCAL_GATEWAY_TIMEOUT" });

    // 2. Network / CORS failure
    globalThis.fetch = vi.fn().mockRejectedValue(new TypeError("Failed to fetch")) as never;
    await expect(
      fetchLocalGatewayModels("http://127.0.0.1:3425/v1"),
    ).rejects.toMatchObject({ code: "LOCAL_GATEWAY_CORS_OR_UNREACHABLE" });

    // 3. HTTP 500
    globalThis.fetch = vi.fn().mockResolvedValue(new Response("err", { status: 500 })) as never;
    await expect(
      fetchLocalGatewayModels("http://127.0.0.1:3425/v1"),
    ).rejects.toMatchObject({ code: "LOCAL_GATEWAY_HTTP_ERROR", status: 500 });

    // 4. Model not found + discovery probe never rejects
    globalThis.fetch = vi.fn(async (url: RequestInfo | URL) => {
      if (String(url).includes("11434")) {
        return new Response(JSON.stringify({ data: [{ id: "qwen2.5:7b" }] }), { status: 200 });
      }
      throw new TypeError("refused");
    }) as never;

    await expect(
      testLocalGatewayConnection("http://127.0.0.1:11434/v1", "missing-model"),
    ).rejects.toMatchObject({ code: "LOCAL_MODEL_NOT_FOUND" });

    const discovered = await discoverLocalGateways({ timeoutMs: 100 });
    expect(discovered).toHaveLength(3);
    expect(discovered.find((d) => d.preset === "ollama")?.ok).toBe(true);
    expect(discovered.find((d) => d.preset === "magpie")?.errorCode).toBe(
      "LOCAL_GATEWAY_CORS_OR_UNREACHABLE",
    );
  });
});
