import type { JobPlan } from '../shared/types';
import { JobManager } from './runJob';

const manager = new JobManager();

chrome.runtime.onMessage.addListener((message: unknown, _sender, sendResponse) => {
  const msg = message as { target?: string; type?: string; id?: string; plan?: JobPlan } | null;
  if (!msg || msg.target !== 'offscreen') return;
  switch (msg.type) {
    case 'startJob':
      sendResponse({ ok: true, job: manager.start(msg.plan as JobPlan) });
      break;
    case 'cancelJob':
      sendResponse({ ok: manager.cancel(String(msg.id ?? '')) });
      break;
    case 'getJobs':
      sendResponse({ jobs: manager.list() });
      break;
    default:
      sendResponse({ error: 'Unknown offscreen message' });
  }
});
