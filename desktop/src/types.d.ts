export {};
declare global { interface Window { smarttestDesktop?: { isDesktop: boolean; token: string; selectProject?: () => Promise<string | null> } } }
