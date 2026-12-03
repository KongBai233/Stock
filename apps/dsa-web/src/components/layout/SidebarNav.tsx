import React, { useEffect, useState } from 'react';
import { Activity, BarChart3, Bell, BriefcaseBusiness, CalendarDays, ClipboardList, Gauge, Home, LogOut, MessageSquareQuote, Search, Settings2 } from 'lucide-react';
import { Link, NavLink } from 'react-router-dom';
import { SCREENING_CONFIG_CHANGED_EVENT, SYSTEM_CONFIG_CHANGED_EVENT, screeningApi } from '../../api/screening';
import { useAuth } from '../../contexts/AuthContext';
import { useAgentChatStore } from '../../stores/agentChatStore';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { UiTextKey } from '../../i18n/uiText';
import { cn } from '../../utils/cn';
import { ConfirmDialog } from '../common/ConfirmDialog';
import { StatusDot } from '../common/StatusDot';
import { UiLanguageToggle } from '../i18n/UiLanguageToggle';
import { ThemeToggle } from '../theme/ThemeToggle';

type SidebarNavProps = {
  collapsed?: boolean;
  onNavigate?: () => void;
  variant?: 'default' | 'rail' | 'topbar';
};

type NavItem = {
  key: string;
  labelKey: UiTextKey;
  to: string;
  icon: React.ComponentType<{ className?: string }>;
  exact?: boolean;
  badge?: 'completion';
  groupStart?: boolean;
};

const NAV_ITEMS: NavItem[] = [
  { key: 'home', labelKey: 'layout.nav.home', to: '/', icon: Home, exact: true },
  { key: 'today', labelKey: 'layout.nav.today', to: '/today', icon: CalendarDays },
  { key: 'chat', labelKey: 'layout.nav.chat', to: '/chat', icon: MessageSquareQuote, badge: 'completion' },
  { key: 'screening', labelKey: 'layout.nav.screening', to: '/screening', icon: Search },
  { key: 'portfolio', labelKey: 'layout.nav.portfolio', to: '/portfolio', icon: BriefcaseBusiness, groupStart: true },
  { key: 'decision-signals', labelKey: 'layout.nav.decisionSignals', to: '/decision-signals', icon: Activity },
  { key: 'paper-trading', labelKey: 'layout.nav.paperTrading', to: '/paper-trading', icon: ClipboardList },
  { key: 'backtest', labelKey: 'layout.nav.backtest', to: '/backtest', icon: BarChart3 },
  { key: 'alerts', labelKey: 'layout.nav.alerts', to: '/alerts', icon: Bell, groupStart: true },
  { key: 'usage', labelKey: 'layout.nav.usage', to: '/usage', icon: Gauge },
  { key: 'settings', labelKey: 'layout.nav.settings', to: '/settings', icon: Settings2 },
];

export const SidebarNav: React.FC<SidebarNavProps> = ({ collapsed = false, onNavigate, variant = 'default' }) => {
  const { authEnabled, logout } = useAuth();
  const { t } = useUiLanguage();
  const completionBadge = useAgentChatStore((state) => state.completionBadge);
  const [showLogoutConfirm, setShowLogoutConfirm] = useState(false);
  const [showScreeningNav, setShowScreeningNav] = useState(false);

  useEffect(() => {
    let active = true;

    const refreshScreeningStatus = async () => {
      try {
        const status = await screeningApi.getStatus();
        if (active) {
          setShowScreeningNav(status.enabled);
        }
      } catch {
        if (active) {
          setShowScreeningNav(false);
        }
      }
    };

    void refreshScreeningStatus();
    window.addEventListener(SCREENING_CONFIG_CHANGED_EVENT, refreshScreeningStatus);
    window.addEventListener(SYSTEM_CONFIG_CHANGED_EVENT, refreshScreeningStatus);

    return () => {
      active = false;
      window.removeEventListener(SCREENING_CONFIG_CHANGED_EVENT, refreshScreeningStatus);
      window.removeEventListener(SYSTEM_CONFIG_CHANGED_EVENT, refreshScreeningStatus);
    };
  }, []);

  const navItems = showScreeningNav ? NAV_ITEMS : NAV_ITEMS.filter((item) => item.key !== 'screening');
  const isTopbar = variant === 'topbar';
  const isRail = variant === 'rail';

  const logoutDialog = (
    <ConfirmDialog
      isOpen={showLogoutConfirm}
      title={t('layout.logoutTitle')}
      message={t('layout.logoutMessage')}
      confirmText={t('layout.logoutConfirm')}
      cancelText={t('common.cancel')}
      isDanger
      onConfirm={() => {
        setShowLogoutConfirm(false);
        onNavigate?.();
        void logout();
      }}
      onCancel={() => setShowLogoutConfirm(false)}
    />
  );

  if (isTopbar) {
    const topItemBase =
      'group relative inline-flex h-10 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl px-2.5 text-[13.5px] font-medium leading-none transition-all duration-200 xl:px-3 xl:text-[15px]';
    const topItemInactive =
      'border border-transparent text-secondary-text hover:bg-background/60 hover:text-foreground dark:hover:bg-white/[0.06]';
    const topItemActive =
      'border border-[hsl(var(--primary)/0.25)] bg-card font-semibold text-[hsl(var(--primary))] shadow-sm dark:border-[hsl(var(--primary)/0.35)] dark:bg-[hsl(var(--primary)/0.14)] dark:shadow-[0_2px_12px_hsl(var(--primary)/0.15)]';
    const topUtilClass =
      'inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl px-2.5 text-[13.5px] font-medium text-secondary-text transition-colors hover:bg-background/60 hover:text-foreground dark:hover:bg-white/[0.06]';
    const topUtilActive =
      'bg-card text-[hsl(var(--primary))] shadow-sm dark:bg-[hsl(var(--primary)/0.14)]';

    return (
      <div className="flex h-full max-w-full items-center justify-center gap-3 xl:gap-5">
        <Link
          to="/"
          onClick={onNavigate}
          className="group relative flex shrink-0 items-center gap-2.5 rounded-2xl px-2 py-1.5 transition-colors hover:bg-[var(--nav-hover-bg)]"
        >
          <div className="relative flex h-9 w-9 items-center justify-center rounded-xl bg-primary-gradient text-[hsl(var(--primary-foreground))] shadow-[0_6px_18px_var(--nav-brand-shadow)] transition-transform duration-200 group-hover:scale-105">
            <BarChart3 className="h-[18px] w-[18px]" />
            <span
              className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-emerald-400 ring-2 ring-background"
              aria-hidden="true"
            />
          </div>
          <span className="bg-gradient-to-r from-foreground via-foreground to-[hsl(var(--primary))] bg-clip-text text-[1.125rem] font-bold tracking-tight text-transparent">
            Stock
          </span>
        </Link>

        <nav
          className="no-scrollbar flex min-w-0 max-w-full items-center gap-0.5 overflow-x-auto rounded-2xl border border-border/60 bg-secondary/60 p-1 shadow-sm dark:border-white/[0.08] dark:bg-white/[0.04] xl:gap-1"
          aria-label={t('layout.mainNav')}
        >
          {navItems.map(({ key, labelKey, to, icon: Icon, exact, badge, groupStart }) => {
            const label = t(labelKey);
            return (
              <React.Fragment key={key}>
                {groupStart ? (
                  <div
                    className="mx-1 h-1 w-1 shrink-0 rounded-full bg-border dark:bg-white/20 xl:mx-1.5"
                    aria-hidden="true"
                  />
                ) : null}
                <NavLink
                  to={to}
                  end={exact}
                  onClick={onNavigate}
                  aria-label={label}
                  className={({ isActive }) => cn(topItemBase, isActive ? topItemActive : topItemInactive)}
                >
                  {({ isActive }) => (
                    <>
                      <Icon
                        className={cn(
                          'hidden h-4 w-4 shrink-0 transition-transform duration-200 xl:inline-block',
                          isActive ? 'text-[hsl(var(--primary))]' : 'text-current group-hover:scale-105',
                        )}
                      />
                      <span>{label}</span>
                      {badge === 'completion' && completionBadge ? (
                        <StatusDot
                          tone="info"
                          data-testid="chat-completion-badge"
                          className="ml-0.5 h-2 w-2 shadow-[0_0_8px_var(--nav-indicator-shadow)]"
                          aria-label={t('layout.newChatMessage')}
                        />
                      ) : null}
                      {isActive ? (
                        <span
                          className="pointer-events-none absolute inset-x-3 bottom-0.5 h-[2px] rounded-full bg-gradient-to-r from-transparent via-[hsl(var(--primary))] to-transparent opacity-85"
                          aria-hidden="true"
                        />
                      ) : null}
                    </>
                  )}
                </NavLink>
              </React.Fragment>
            );
          })}
        </nav>

        <div className="flex shrink-0 items-center gap-0.5 rounded-2xl border border-border/60 bg-secondary/60 p-1 shadow-sm dark:border-white/[0.08] dark:bg-white/[0.04]">
          <ThemeToggle
            variant="default"
            wrapperClassName=""
            triggerClassName={topUtilClass}
            triggerActiveClassName={topUtilActive}
            iconClassName="h-4 w-4 shrink-0"
            labelClassName="hidden xl:inline"
          />
          <UiLanguageToggle
            variant="default"
            wrapperClassName=""
            triggerClassName={topUtilClass}
            iconClassName="h-4 w-4 shrink-0"
            labelClassName="hidden xl:inline"
          />
          {authEnabled ? (
            <button
              type="button"
              onClick={() => setShowLogoutConfirm(true)}
              className={topUtilClass}
              aria-label={t('layout.logout')}
            >
              <LogOut className="h-4 w-4 shrink-0" />
              <span className="hidden xl:inline">{t('layout.logout')}</span>
            </button>
          ) : null}
        </div>

        {logoutDialog}
      </div>
    );
  }

  const itemBaseClass = cn(
    'group relative flex h-[var(--nav-item-height)] w-full items-center overflow-hidden rounded-2xl border border-transparent text-sm leading-none text-secondary-text transition-all',
    isRail
      ? 'justify-center gap-2.5 px-2'
      : collapsed
        ? 'justify-center px-0'
        : 'gap-3 px-[var(--nav-item-padding-x)]'
  );
  const itemInteractiveClass = cn(
    itemBaseClass,
    'hover:bg-[var(--nav-hover-bg)] hover:text-foreground'
  );
  const itemActiveClass = 'border-[var(--nav-active-border)] bg-[var(--nav-active-bg)] font-medium text-[hsl(var(--primary))]';
  const itemIconClass = cn(isRail ? 'h-[18px] w-[18px]' : 'h-5 w-5', 'shrink-0');
  const itemLabelClass = cn('truncate', isRail ? 'text-center' : '');

  return (
    <div className="flex h-full flex-col">
      <div
        className={cn(
          'flex items-center',
          isRail ? 'mb-5 justify-center gap-2 pt-1' : 'mb-4 gap-2 px-1',
          collapsed || isRail ? 'justify-center' : ''
        )}
      >
        <div
          className={cn(
            'flex items-center justify-center bg-primary-gradient text-[hsl(var(--primary-foreground))] shadow-[0_12px_28px_var(--nav-brand-shadow)]',
            isRail ? 'h-9 w-9 rounded-[1rem]' : 'h-10 w-10 rounded-2xl'
          )}
        >
          <BarChart3 className={cn(isRail ? 'h-[19px] w-[19px]' : 'h-5 w-5')} />
        </div>
        {!collapsed ? (
          <p className={cn('min-w-0 truncate font-bold tracking-tight text-foreground', isRail ? 'text-[1rem] leading-none' : 'text-base')}>Stock</p>
        ) : null}
      </div>

      <nav className={cn('flex flex-col gap-1.5', isRail ? '' : 'flex-1')} aria-label={t('layout.mainNav')}>
        {navItems.map(({ key, labelKey, to, icon: Icon, exact, badge, groupStart }) => {
          const label = t(labelKey);
          return (
            <React.Fragment key={key}>
              {groupStart ? (
                <div
                  className={cn(
                    'my-1 h-px bg-border/60',
                    isRail ? 'mx-2' : 'mx-3',
                  )}
                  aria-hidden="true"
                />
              ) : null}
              <NavLink
                to={to}
                end={exact}
                onClick={onNavigate}
                aria-label={label}
                className={({ isActive }) =>
                  cn(
                    itemInteractiveClass,
                    isActive ? itemActiveClass : ''
                  )
                }
              >
                {({ isActive }) => (
                  <>
                    <Icon className={cn(itemIconClass, isActive ? 'text-[var(--nav-icon-active)]' : 'text-current')} />
                    {!collapsed ? <span className={itemLabelClass}>{label}</span> : null}
                    {badge === 'completion' && completionBadge ? (
                      <StatusDot
                        tone="info"
                        data-testid="chat-completion-badge"
                        className={cn(
                          'absolute right-3 border-2 border-background shadow-[0_0_10px_var(--nav-indicator-shadow)]',
                          collapsed ? 'right-2 top-2' : ''
                        )}
                        aria-label={t('layout.newChatMessage')}
                      />
                    ) : null}
                  </>
                )}
              </NavLink>
            </React.Fragment>
          );
        })}

        <div className={cn('my-1 h-px bg-border/60', isRail ? 'mx-2' : 'mx-3')} aria-hidden="true" />

        <ThemeToggle
          variant={isRail ? 'rail' : 'nav'}
          collapsed={collapsed}
          wrapperClassName="w-full"
          triggerClassName={itemInteractiveClass}
          triggerActiveClassName={itemActiveClass}
          iconClassName={itemIconClass}
          labelClassName={itemLabelClass}
        />
        <UiLanguageToggle
          variant={isRail ? 'rail' : 'nav'}
          collapsed={collapsed}
          wrapperClassName="w-full"
          triggerClassName={itemInteractiveClass}
          iconClassName={itemIconClass}
          labelClassName={itemLabelClass}
        />
      </nav>

      {authEnabled ? (
        <button
          type="button"
          onClick={() => setShowLogoutConfirm(true)}
          className={cn(
            itemInteractiveClass,
            isRail ? 'mt-1.5' : 'mt-5'
          )}
        >
          <LogOut className={itemIconClass} />
          {!collapsed ? <span className={itemLabelClass}>{t('layout.logout')}</span> : null}
        </button>
      ) : null}

      {logoutDialog}
    </div>
  );
};
