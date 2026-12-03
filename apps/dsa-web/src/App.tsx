import type React from 'react';
import { lazy, useEffect } from 'react';
import { BrowserRouter as Router, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { ApiErrorAlert, Shell } from './components/common';
import {
  PageLoadingFallback,
  RouteOutletBoundary,
  StandaloneRouteBoundary,
} from './components/layout/RouteBoundary';
import { AuthProvider, useAuth } from './contexts/AuthContext';
import { UiLanguageProvider, useUiLanguage } from './contexts/UiLanguageContext';
import { useAgentChatStore } from './stores/agentChatStore';
import './App.css';

const HomePage = lazy(() => import('./pages/HomePage'));
const BacktestPage = lazy(() => import('./pages/BacktestPage'));
const SettingsPage = lazy(() => import('./pages/SettingsPage'));
const LoginPage = lazy(() => import('./pages/LoginPage'));
const NotFoundPage = lazy(() => import('./pages/NotFoundPage'));
const ChatPage = lazy(() => import('./pages/ChatPage'));
const PortfolioPage = lazy(() => import('./pages/PortfolioPage'));
const TodayOverviewPage = lazy(() => import('./pages/TodayOverviewPage'));
const SecurityWorkspacePage = lazy(() => import('./pages/SecurityWorkspacePage'));
const PaperTradingPage = lazy(() => import('./pages/PaperTradingPage'));
const DecisionSignalsPage = lazy(() => import('./pages/DecisionSignalsPage'));
const AlertsPage = lazy(() => import('./pages/AlertsPage'));
const TokenUsagePage = lazy(() => import('./pages/TokenUsagePage'));
const StockScreeningPage = lazy(() => import('./pages/StockScreeningPage'));

const AppContent: React.FC = () => {
  const location = useLocation();
  const { authEnabled, loggedIn, isLoading, loadError, refreshStatus } = useAuth();
  const { t } = useUiLanguage();

  useEffect(() => {
    useAgentChatStore.getState().setCurrentRoute(location.pathname);
  }, [location.pathname]);

  useEffect(() => {
    const pathname = location.pathname;
    let pageTitle: string;
    const securityMatch = pathname.match(/^\/securities\/[^/]+\/([^/]+)/);

    if (pathname === '/') {
      pageTitle = t('layout.route.home.title');
    } else if (pathname.startsWith('/today')) {
      pageTitle = t('layout.nav.today');
    } else if (pathname.startsWith('/chat')) {
      pageTitle = t('layout.route.chat.title');
    } else if (pathname.startsWith('/screening')) {
      pageTitle = t('layout.route.screening.title');
    } else if (pathname.startsWith('/portfolio')) {
      pageTitle = t('layout.route.portfolio.title');
    } else if (pathname.startsWith('/decision-signals')) {
      pageTitle = t('layout.route.decisionSignals.title');
    } else if (pathname.startsWith('/paper-trading')) {
      pageTitle = t('layout.nav.paperTrading');
    } else if (pathname.startsWith('/backtest')) {
      pageTitle = t('layout.route.backtest.title');
    } else if (pathname.startsWith('/alerts')) {
      pageTitle = t('layout.route.alerts.title');
    } else if (pathname.startsWith('/usage')) {
      pageTitle = t('layout.route.usage.title');
    } else if (pathname.startsWith('/settings')) {
      pageTitle = t('layout.route.settings.title');
    } else if (securityMatch) {
      const symbol = decodeURIComponent(securityMatch[1]);
      pageTitle = `${symbol} · ${t('layout.route.security.title')}`;
    } else if (pathname.startsWith('/login')) {
      pageTitle = t('layout.route.login.title');
    } else {
      pageTitle = t('layout.route.notFound.title');
    }

    document.title = `${pageTitle} - Stock`;
  }, [location.pathname, t]);

  if (isLoading) {
    return <PageLoadingFallback />;
  }

  if (loadError) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-4 bg-base px-4">
        <div className="w-full max-w-lg">
          <ApiErrorAlert error={loadError} />
        </div>
        <button
          type="button"
          className="btn-primary"
          onClick={() => void refreshStatus()}
        >
          {t('common.retry')}
        </button>
      </div>
    );
  }

  if (authEnabled && !loggedIn) {
    if (location.pathname === '/login') {
      return (
        <StandaloneRouteBoundary>
          <LoginPage />
        </StandaloneRouteBoundary>
      );
    }
    const redirect = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/login?redirect=${redirect}`} replace />;
  }

  if (location.pathname === '/login') {
    return <Navigate to="/" replace />;
  }

  return (
    <Routes>
      <Route
        element={(
          <Shell>
            <RouteOutletBoundary />
          </Shell>
        )}
      >
        <Route path="/" element={<HomePage />} />
        <Route path="/chat" element={<ChatPage />} />
        <Route path="/portfolio" element={<PortfolioPage />} />
        <Route path="/today" element={<TodayOverviewPage />} />
        <Route path="/securities/:market/:symbol" element={<SecurityWorkspacePage />} />
        <Route path="/paper-trading" element={<PaperTradingPage />} />
        <Route path="/decision-signals" element={<DecisionSignalsPage />} />
        <Route path="/screening" element={<StockScreeningPage />} />
        <Route path="/backtest" element={<BacktestPage />} />
        <Route path="/alerts" element={<AlertsPage />} />
        <Route path="/usage" element={<TokenUsagePage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
};

const App: React.FC = () => {
  return (
    <UiLanguageProvider>
      <Router>
        <AuthProvider>
          <AppContent />
        </AuthProvider>
      </Router>
    </UiLanguageProvider>
  );
};

export default App;
