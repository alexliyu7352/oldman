import axios, {
  AxiosError,
  AxiosHeaders,
  isAxiosError,
  isCancel,
  type AxiosAdapter,
  type AxiosInstance,
  type AxiosRequestConfig,
  type CreateAxiosDefaults,
  type RawAxiosHeaders
} from "axios";
import { getCsrfToken, isStateChangingMethod } from "./csrf";
import { isSameOriginRequest } from "./urls";
import { abortable, isCanceledError } from "../services/abort";

export type HttpMethod = "get" | "post" | "put" | "patch" | "delete";
type RequestSignal = NonNullable<AxiosRequestConfig["signal"]>;

export interface HttpResult<T> {
  data: T;
  status: number;
}

export interface HttpRequestConfig extends AxiosRequestConfig {
  redirectOnAuth?: boolean;
}

export interface HttpClientOptions {
  baseURL?: string;
  timeout?: number;
  withCredentials?: boolean;
  adapter?: AxiosAdapter;
  authLoginPath?: string;
  onError?: HttpErrorHandler;
  onAuthRedirect?: (url: string) => void;
  signal?: AbortSignal;
}

export interface HttpErrorInfo {
  data?: unknown;
  error: unknown;
  isAxiosError: boolean;
  isCanceled: boolean;
  isNetworkError: boolean;
  method?: string;
  status?: number;
  url?: string;
}

export type HttpErrorHandler = (info: HttpErrorInfo) => void | Promise<void>;

export interface HttpClient {
  readonly axios: AxiosInstance;
  requestJson?<T>(method: HttpMethod, url: string, data?: unknown, config?: HttpRequestConfig): Promise<T>;
  getJson<T>(url: string, config?: HttpRequestConfig): Promise<T>;
  postJson<T>(url: string, data?: unknown, config?: HttpRequestConfig): Promise<T>;
  html(url: string, config?: HttpRequestConfig): Promise<string>;
  postForm<T>(url: string, form: HTMLFormElement, config?: HttpRequestConfig, submitter?: HTMLElement): Promise<HttpResult<T>>;
}

/** How long a request the browser dropped waits before it fails; a page being left is usually gone by then. */
const LEAVING_PAGE_MS = 5000;

/**
 * Whether the browser dropped this request by itself, as Firefox does with all of them when a navigation starts.
 *
 * 超时是同一个代码，只能靠文字分开；我们自己取消的是 CanceledError，不会到这里。
 */
function droppedByBrowser(error: unknown): boolean {
  return isAxiosError(error) && error.code === AxiosError.ECONNABORTED && error.message === "Request aborted";
}

/** 每个请求的合成信号解注册函数,按 axios config 对象索引。 */
const signalDisposers = new WeakMap<object, () => void>();

function disposeCombinedSignal(config: unknown): void {
  if (!config || typeof config !== "object") return;
  const dispose = signalDisposers.get(config);
  if (!dispose) return;
  signalDisposers.delete(config);
  dispose();
}

export function createHttpClient(options: HttpClientOptions = {}): HttpClient {
  const defaults: CreateAxiosDefaults = {
    baseURL: options.baseURL ?? "",
    timeout: options.timeout ?? 30000,
    withCredentials: options.withCredentials ?? true
  };

  if (options.adapter) {
    defaults.adapter = options.adapter;
  }

  const instance = axios.create(defaults);

  instance.interceptors.request.use((config) => {
    const headers = AxiosHeaders.from(config.headers);
    headers.set("X-Requested-With", "XMLHttpRequest");

    if (isStateChangingMethod(config.method ?? "get") && isSameOriginRequest(config.url, config.baseURL ?? defaults.baseURL)) {
      const token = getCsrfToken();
      if (token) headers.set("X-CSRFToken", token);
    }

    config.headers = headers;
    const combined = combineAbortSignals(options.signal, config.signal);
    if (combined) {
      config.signal = combined.signal;
      // 合成信号没有"请求结束"事件,解注册只能挂在请求生命周期上;config 对象在响应
      // 拦截器里是同一个引用,所以用它做键。WeakMap 保证异常路径也不会把 config 留住。
      if (combined.dispose) signalDisposers.set(config, combined.dispose);
    }
    return config;
  });

  instance.interceptors.response.use(
    (response) => {
      disposeCombinedSignal(response.config);
      return response;
    },
    async (error: unknown) => {
      const config = (error as { config?: AxiosRequestConfig } | undefined)?.config;
      try {
        // Firefox drops requests before it knows whether the page goes away or a download starts.
        // 真的离开时，页面和这个计时器一起消失，不会闪一下错误；点的是下载，页面还在，请求也不会自己重发，到时照常报错。
        // 等的时候这个请求被取消（页面换掉、组件发了新的请求）就立刻以取消结束，所以信号要等完才解注册。
        if (droppedByBrowser(error)) {
          const signal = config?.signal && isAbortSignal(config.signal) ? config.signal : undefined;
          await abortable(new Promise((resolve) => setTimeout(resolve, LEAVING_PAGE_MS)), signal);
        }
      } finally {
        disposeCombinedSignal(config);
      }
      if (isCancel(error)) return Promise.reject(error);
      const authRedirected = handleAuthRedirect(error, options.onAuthRedirect, options.authLoginPath);
      if (authRedirected) return Promise.reject(error);
      try {
        await options.onError?.(normalizeHttpError(error));
      } catch {
        // 错误钩子只处理弹窗、跳转等副作用，保留 Axios 原始 rejection。
      }

      return Promise.reject(error);
    }
  );

  return {
    axios: instance,
    async requestJson<T>(method: HttpMethod, url: string, data?: unknown, config?: AxiosRequestConfig) {
      const response = await instance.request<T>({
        ...config,
        headers: withAccept(config, "application/json"),
        method,
        url,
        data
      });
      return response.data;
    },
    async getJson<T>(url: string, config?: AxiosRequestConfig) {
      const response = await instance.get<T>(url, {
        ...config,
        headers: withAccept(config, "application/json")
      });
      return response.data;
    },
    async postJson<T>(url: string, data?: unknown, config?: AxiosRequestConfig) {
      const response = await instance.post<T>(url, data, {
        ...config,
        headers: withAccept(config, "application/json")
      });
      return response.data;
    },
    async html(url: string, config?: AxiosRequestConfig) {
      const response = await instance.get<string>(url, {
        ...config,
        headers: withAccept(config, "text/html"),
        responseType: "text"
      });
      return response.data;
    },
    async postForm<T>(url: string, form: HTMLFormElement, config?: AxiosRequestConfig, submitter?: HTMLElement) {
      const data = formData(form, submitter);
      const response = await instance.request<T>({
        ...config,
        method: config?.method ?? "post",
        url,
        data
      });
      return { data: response.data, status: response.status };
    }
  };
}

function withAccept(config: HttpRequestConfig | undefined, accept: string): AxiosHeaders {
  const headers = AxiosHeaders.from(config?.headers as AxiosHeaders | RawAxiosHeaders | string | undefined);
  headers.set("Accept", accept);
  return headers;
}

export function normalizeHttpError(error: unknown): HttpErrorInfo {
  const axiosError = isAxiosError(error);
  const canceled = isCanceledError(error);
  const response = axiosError ? error.response : undefined;
  const config = axiosError ? error.config : undefined;
  const status = response?.status;
  const data = response?.data;
  const method = config?.method;
  const url = config?.url;

  return {
    error,
    isAxiosError: axiosError,
    isCanceled: canceled,
    isNetworkError: axiosError && !response && !canceled,
    ...(data !== undefined ? { data } : {}),
    ...(method ? { method } : {}),
    ...(status !== undefined ? { status } : {}),
    ...(url ? { url } : {})
  };
}

/**
 * 把一次失败换成给用户看的一句话。
 *
 * 请求错误：框架自己的 API 响应（带数字 `error_code`）里有 `message` 就用它，那是写给用户、已按
 * 请求语言翻译过的；服务器生成的错误体（`{description, status, message}`）是英文诊断，不用。其余
 * 按状态码落到本地文案，403 是 "Permission denied"，其余是 "Request failed"。Axios 自己的英文
 * （"Request failed with status code 403"、"Network Error"）从不展示。
 * 不是请求的错误（组件自己抛的、已经带好文案的异常）照旧用它的 message。
 */
export function httpErrorMessage(error: unknown, i18n: { t(message: string): string }): string {
  const info = normalizeHttpError(error);
  if (!info.isAxiosError) return error instanceof Error ? error.message : i18n.t("Request failed");
  const payload = typeof info.data === "object" && info.data !== null ? (info.data as { error_code?: unknown; message?: unknown }) : undefined;
  if (payload && typeof payload.error_code === "number" && typeof payload.message === "string" && payload.message.trim().length > 0) {
    return payload.message;
  }
  return info.status === 403 ? i18n.t("Permission denied") : i18n.t("Request failed");
}

function handleAuthRedirect(
  error: unknown,
  onAuthRedirect: ((url: string) => void) | undefined,
  // The server names its login page in the 401 (`data.login_url`); this is only for one that does not.
  authLoginPath: string | undefined
): boolean {
  if (!onAuthRedirect || !isAxiosError(error)) return false;
  if ((error.config as HttpRequestConfig | undefined)?.redirectOnAuth === false) {
    return false;
  }
  const response = error.response;
  if (!response || response.status !== 401) return false;
  const payload = authenticationPayload(response.data, response.headers);
  if (!isAuthenticationRequiredPayload(payload)) return false;
  const loginUrl = safeLoginUrl(payload.data?.login_url) ?? safeLoginUrl(authLoginPath);
  if (!loginUrl) return false;
  loginUrl.searchParams.set("next", `${window.location.pathname}${window.location.search}${window.location.hash}`);
  onAuthRedirect(`${loginUrl.pathname}${loginUrl.search}${loginUrl.hash}`);
  return true;
}

function authenticationPayload(data: unknown, headers: unknown): unknown {
  if (typeof data !== "string") return data;
  const contentType = String(AxiosHeaders.from(headers as RawAxiosHeaders).get("content-type") ?? "").toLowerCase();
  if (!contentType.includes("json")) return data;
  try {
    return JSON.parse(data) as unknown;
  } catch {
    return data;
  }
}

function isAuthenticationRequiredPayload(payload: unknown): payload is {
  error_code: 1401;
  data?: { login_url?: unknown };
} {
  return Boolean(payload && typeof payload === "object" && (payload as { error_code?: unknown }).error_code === 1401);
}

function safeLoginUrl(value: unknown): URL | null {
  if (typeof value !== "string" || !value || value.startsWith("//") || value.includes("\\")) return null;
  try {
    const url = new URL(value, window.location.href);
    return url.origin === window.location.origin && /^https?:$/.test(url.protocol) ? url : null;
  } catch {
    return null;
  }
}

/**
 * 把作用域信号和单次请求的信号合成一个。
 *
 * 回退分支必须把 `dispose` 一并交出去:`{ once: true }` 只在**触发时**摘除监听器,
 * 而请求正常结束时它不触发,于是每发一个请求就在长命的作用域信号上永久多留一个闭包
 * (闭包还持有那次请求的 `AbortController`)。合成信号本身没有"请求结束"的事件可挂,
 * 所以解注册只能由请求生命周期来触发——见 `createHttpClient` 里的两条响应拦截器。
 *
 * `AbortSignal.any` 那条主路径不需要 `dispose`:规范保证复合信号可被回收。
 */
function combineAbortSignals(
  defaultSignal: AbortSignal | undefined,
  requestSignal: RequestSignal | undefined
): CombinedAbortSignal | undefined {
  if (!defaultSignal) return requestSignal ? { signal: requestSignal } : undefined;
  if (!requestSignal) return { signal: defaultSignal };
  if (defaultSignal === requestSignal) return { signal: defaultSignal };

  if (typeof AbortSignal.any === "function" && isAbortSignal(requestSignal)) {
    return { signal: AbortSignal.any([defaultSignal, requestSignal]) };
  }

  const controller = new AbortController();
  const abort = () => controller.abort();
  if (defaultSignal.aborted || requestSignal.aborted) {
    abort();
    return { signal: controller.signal };
  }

  defaultSignal.addEventListener("abort", abort, { once: true });
  addAbortListener(requestSignal, abort);
  return {
    signal: controller.signal,
    dispose: () => {
      defaultSignal.removeEventListener("abort", abort);
      removeAbortListener(requestSignal, abort);
    }
  };
}

interface CombinedAbortSignal {
  signal: RequestSignal;
  /** 只有回退分支有:请求结束时必须调用,否则监听器会留在作用域信号上。 */
  dispose?: () => void;
}

function isAbortSignal(signal: RequestSignal): signal is AbortSignal {
  return typeof (signal as AbortSignal).addEventListener === "function";
}

function addAbortListener(signal: RequestSignal, listener: () => void): void {
  if (isAbortSignal(signal)) {
    signal.addEventListener("abort", listener, { once: true });
  }
}

function removeAbortListener(signal: RequestSignal, listener: () => void): void {
  if (isAbortSignal(signal)) {
    signal.removeEventListener("abort", listener);
  }
}

function formData(form: HTMLFormElement, submitter?: HTMLElement): FormData {
  const fallbackBase = submitter ? new FormData(form) : undefined;
  const data = submitter ? new FormData(form, submitter) : new FormData(form);
  if (submitter && fallbackBase) appendSubmitterFallback(data, fallbackBase, submitter);
  return data;
}

function appendSubmitterFallback(data: FormData, fallbackBase: FormData, submitter: HTMLElement): void {
  if (!(submitter instanceof HTMLButtonElement || submitter instanceof HTMLInputElement)) return;
  if (!submitter.name) return;

  const nativeCount = data.getAll(submitter.name).length;
  const baseCount = fallbackBase.getAll(submitter.name).length;
  if (nativeCount === baseCount) data.append(submitter.name, submitter.value);
}
