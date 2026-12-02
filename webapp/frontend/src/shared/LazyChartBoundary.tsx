import {
  Component,
  Suspense,
  createContext,
  lazy,
  useContext,
  type ComponentType,
  type ErrorInfo,
  type ReactNode,
} from "react";
import { AlertCircle, RefreshCw } from "lucide-react";

const LazyRetryContext = createContext(0);

const CHUNK_ERROR_RE =
  /Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module|Unable to preload CSS|ChunkLoadError/i;

export function isChunkLoadError(error: unknown): boolean {
  const msg = error instanceof Error ? `${error.name} ${error.message}` : String(error ?? "");
  return CHUNK_ERROR_RE.test(msg);
}

/**
 * Wraps `React.lazy` with one automatic short retry for transient network drops and recreates
 * the lazy wrapper whenever an enclosing `LazyChartBoundary` increments its retry nonce.
 */
export function lazyWithRetry<P extends object>(
  importer: () => Promise<{ default: ComponentType<P> }>,
  retryDelayMs = 250,
): ComponentType<P> {
  const buildLazy = (): ComponentType<P> =>
    lazy(() =>
      importer().catch(
        () =>
          new Promise<{ default: ComponentType<P> }>((resolve, reject) => {
            window.setTimeout(() => {
              importer().then(resolve, reject);
            }, retryDelayMs);
          }),
      ),
    );

  let cachedNonce = 0;
  let LazyComp = buildLazy();

  function RetryableLazy(props: P) {
    const nonce = useContext(LazyRetryContext);
    if (nonce !== cachedNonce) {
      cachedNonce = nonce;
      LazyComp = buildLazy();
    }
    return <LazyComp {...props} />;
  }

  return RetryableLazy;
}

interface LazyChartBoundaryProps {
  fallback: ReactNode;
  children: ReactNode;
}

interface ChartBoundaryState {
  error: unknown;
  retryNonce: number;
}

interface BoundaryState {
  error: unknown;
}

/**
 * Isolates lazy chart Suspense + chunk/render errors so a post-deploy 404 or chart failure
 * never unmounts the conversation or hides the report summary and coaching markdown.
 */
export class LazyChartBoundary extends Component<LazyChartBoundaryProps, ChartBoundaryState> {
  state: ChartBoundaryState = { error: null, retryNonce: 0 };

  static getDerivedStateFromError(error: unknown): Partial<ChartBoundaryState> {
    return { error };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.warn("LazyChartBoundary caught chart error:", error, info.componentStack);
  }

  private handleRetry = () => {
    this.setState((prev) => ({ error: null, retryNonce: prev.retryNonce + 1 }));
  };

  render() {
    if (this.state.error !== null) {
      const staleChunk = isChunkLoadError(this.state.error);
      return (
        <div
          role="alert"
          data-testid="lazy-chart-fallback"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber-200 bg-amber-50/80 px-4 py-3.5 text-sm text-amber-950"
        >
          <div className="flex items-start gap-2.5">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
            <div>
              <p className="font-semibold">
                {staleChunk
                  ? "App updated in the background — reload to load interactive charts"
                  : "Interactive chart could not be displayed"}
              </p>
              <p className="text-xs text-amber-800 mt-0.5">
                {staleChunk
                  ? "Your report summary and coaching analysis on this page remain intact."
                  : "You can retry loading the chart or reload the page."}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={this.handleRetry}
              className="inline-flex items-center gap-1.5 rounded-xl border border-amber-300 bg-white px-3 py-1.5 text-xs font-semibold text-amber-900 hover:bg-amber-100/60 cursor-pointer"
            >
              Retry
            </button>
            {staleChunk && (
              <button
                type="button"
                onClick={() => window.location.reload()}
                className="inline-flex items-center gap-1.5 rounded-xl bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 cursor-pointer"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Reload page
              </button>
            )}
          </div>
        </div>
      );
    }

    return (
      <LazyRetryContext.Provider value={this.state.retryNonce}>
        <Suspense fallback={this.props.fallback}>{this.props.children}</Suspense>
      </LazyRetryContext.Provider>
    );
  }
}

/**
 * Top-level safety net around `<App />` so an unexpected render or chunk error never leaves a blank white screen.
 */
export class AppErrorBoundary extends Component<{ children: ReactNode }, BoundaryState> {
  state: BoundaryState = { error: null };

  static getDerivedStateFromError(error: unknown): BoundaryState {
    return { error };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error("AppErrorBoundary caught uncaught UI error:", error, info.componentStack);
  }

  render() {
    if (this.state.error !== null) {
      const staleChunk = isChunkLoadError(this.state.error);
      return (
        <div className="min-h-screen bg-slate-50 flex items-center justify-center p-6">
          <div
            role="alert"
            className="max-w-md w-full rounded-2xl border border-slate-200 bg-white p-6 shadow-card space-y-4 text-center"
          >
            <div className="mx-auto flex h-10 w-10 items-center justify-center rounded-xl bg-amber-100 text-amber-700">
              <AlertCircle className="h-5 w-5" />
            </div>
            <div className="space-y-1">
              <h1 className="font-display text-lg font-bold text-slate-900">
                {staleChunk ? "New version available" : "Something went wrong"}
              </h1>
              <p className="text-sm text-slate-600">
                {staleChunk
                  ? "AI Running Coach was updated since this tab was opened. Reload to continue with the latest version."
                  : "An unexpected display error occurred. Reload the page to continue."}
              </p>
            </div>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white hover:bg-slate-800 cursor-pointer"
            >
              <RefreshCw className="h-4 w-4" />
              Reload page
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
