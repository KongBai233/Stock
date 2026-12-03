import type React from 'react';
import { useEffect, useState } from 'react';
import { BarChart3, Menu } from 'lucide-react';
import { Link, Outlet } from 'react-router-dom';
import { Drawer } from '../common/Drawer';
import { SidebarNav } from './SidebarNav';
import { ThemeToggle } from '../theme/ThemeToggle';
import { UiLanguageToggle } from '../i18n/UiLanguageToggle';
import { useUiLanguage } from '../../contexts/UiLanguageContext';

type ShellProps = {
  children?: React.ReactNode;
};

export const Shell: React.FC<ShellProps> = ({ children }) => {
  const [mobileOpen, setMobileOpen] = useState(false);
  const { t } = useUiLanguage();

  useEffect(() => {
    if (!mobileOpen) {
      return undefined;
    }

    const handleResize = () => {
      if (window.innerWidth >= 1024) {
        setMobileOpen(false);
      }
    };

    window.addEventListener('resize', handleResize);
    return () => {
      window.removeEventListener('resize', handleResize);
    };
  }, [mobileOpen]);

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground">
      {/* Mobile compact top bar */}
      <div className="fixed inset-x-0 top-0 z-40 flex h-14 items-center justify-between border-b border-border/60 bg-background/85 px-3 backdrop-blur-md lg:hidden">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setMobileOpen(true)}
            className="inline-flex h-9 w-9 items-center justify-center rounded-xl border border-border/70 bg-card/85 text-secondary-text shadow-soft-card transition-colors hover:bg-hover hover:text-foreground"
            aria-label={t('layout.openNav')}
          >
            <Menu className="h-5 w-5" />
          </button>
          <Link to="/" className="flex items-center gap-2">
            <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-primary-gradient text-[hsl(var(--primary-foreground))] shadow-[0_6px_16px_var(--nav-brand-shadow)]">
              <BarChart3 className="h-4 w-4" />
            </span>
            <span className="text-base font-bold tracking-tight text-foreground">Stock</span>
          </Link>
        </div>
        <div className="flex items-center gap-2">
          <UiLanguageToggle />
          <ThemeToggle />
        </div>
      </div>

      {/* Desktop sticky centered top navigation bar */}
      <header
        className="sticky top-0 z-40 hidden w-full border-b border-border/60 bg-background/85 backdrop-blur-md lg:block"
        aria-label={t('layout.desktopSidebar')}
      >
        <div className="mx-auto flex h-16 w-full max-w-[1920px] items-center justify-center px-4 lg:px-6">
          <SidebarNav variant="topbar" onNavigate={() => setMobileOpen(false)} />
        </div>
      </header>

      <div className="mx-auto flex w-full max-w-[1920px] flex-1 flex-col px-3 py-3 sm:px-4 sm:py-4 lg:px-6 lg:py-3">
        <main className="min-h-0 min-w-0 flex-1 pt-14 lg:pt-0 touch-pan-y">
          {children ?? <Outlet />}
        </main>
      </div>

      <Drawer
        isOpen={mobileOpen}
        onClose={() => setMobileOpen(false)}
        title={t('layout.navMenu')}
        width="max-w-xs"
        zIndex={90}
        side="left"
      >
        <SidebarNav onNavigate={() => setMobileOpen(false)} />
      </Drawer>
    </div>
  );
};
