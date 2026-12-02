/**
 * JobRadar Background Service Worker (Manifest V3)
 * Handles alarms, notifications, and data sync.
 */

import { storage } from './lib/storage.js';
import { api, isWithinPostingAge } from './lib/api.js';
import { formatBadgeText, isEthiopiaEligible } from './lib/filters.js';
import { showJobNotification } from './lib/notifications.js';

const ALARM_NAME = 'jobradar-sync';
const SYNC_INTERVAL_MINUTES = 30; // Adjust as needed

// ----- Initialization -----
chrome.runtime.onInstalled.addListener(async (details) => {
  console.log('[JobRadar] Installed:', details.reason);

  // Set default settings
  const existing = await storage.getSettings();
  if (!existing.initialized) {
    await storage.setSettings({
      initialized: true,
      apiUrl: 'http://127.0.0.1:8765',
      apiKey: '',
      supabaseUrl: '',
      supabaseAnonKey: '',
      minScore: 50,
      syncIntervalMinutes: SYNC_INTERVAL_MINUTES,
      notificationsEnabled: true,
      categories: ['design', 'frontend', 'wordpress', 'marketing'],
      theme: 'system',
    });
  }

  // Create alarm
  await setupAlarm();
  await refreshBadgeFromStorage();
});

chrome.runtime.onStartup.addListener(async () => {
  await setupAlarm();
  await refreshBadgeFromStorage();
});

chrome.storage.onChanged.addListener((changes, areaName) => {
  if (areaName === 'local' && changes.jobradar_jobs) {
    refreshBadgeFromStorage();
  }
});

async function setupAlarm() {
  const existing = await chrome.alarms.get(ALARM_NAME);
  if (!existing) {
    const settings = await storage.getSettings();
    const interval = settings.syncIntervalMinutes || SYNC_INTERVAL_MINUTES;
    chrome.alarms.create(ALARM_NAME, {
      delayInMinutes: 1,
      periodInMinutes: interval,
    });
    console.log(`[JobRadar] Alarm set: every ${interval} minutes`);
  }
}

// ----- Alarm handler -----
chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name === ALARM_NAME) {
    console.log('[JobRadar] Alarm fired — syncing jobs');
    await syncJobs();
  }
});

// ----- Manual sync via message -----
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message.type === 'SYNC_NOW') {
    syncJobs().then((result) => sendResponse({ ok: !result?.error, ...result }));
    return true; // keep channel open for async
  }
  if (message.type === 'GET_BADGE') {
    refreshBadgeFromStorage().then((count) => sendResponse({ count }));
    return true;
  }
  if (message.type === 'UPDATE_BADGE') {
    if (typeof message.count === 'number') {
      updateBadge(message.count);
      sendResponse({ count: message.count });
      return false;
    }
    refreshBadgeFromStorage().then((count) => sendResponse({ count }));
    return true;
  }
});

async function refreshBadgeFromStorage() {
  try {
    await storage.pruneExpiredJobs(24);
    const count = await storage.getNewJobCount();
    updateBadge(count);
    return count;
  } catch (err) {
    console.warn('[JobRadar] Failed to refresh badge from storage:', err);
    updateBadge(0);
    return 0;
  }
}

// ----- Core sync function -----
async function syncJobs() {
  const settings = await storage.getSettings();
  const apiUrl = settings.apiUrl || 'http://127.0.0.1:8765';
  const minScore = settings.minScore || 50;
  const categories = settings.categories || ['design', 'frontend', 'wordpress', 'marketing'];

  let newJobCount = 0;

  try {
    let result = null;

    // Try local API first
    const isLocalAlive = await api.checkHealth(apiUrl, { apiKey: settings.apiKey || '' });
    if (isLocalAlive) {
      result = await api.fetchJobs(apiUrl, {
        min_score: minScore,
        limit: 200,
        apiKey: settings.apiKey || '',
      });
      try {
        const uaeRes = await api.fetchUaeSources(apiUrl, { apiKey: settings.apiKey || '' });
        if (Array.isArray(uaeRes?.uae_sources) && uaeRes.uae_sources.length > 0) {
          await storage.setUaeSources(uaeRes.uae_sources);
        }
      } catch {
        // Ignore if UAE sources endpoint not available
      }
    } else if (settings.githubRepo) {
      // Direct Cloud Mode: fetch data/job_state.json directly from GitHub
      result = await api.fetchJobsFromGitHub(settings.githubRepo, {
        token: settings.githubToken || '',
        branch: settings.githubBranch || 'main',
        min_score: minScore,
        limit: 200,
      });
      if (Array.isArray(result?.uae_sources) && result.uae_sources.length > 0) {
        await storage.setUaeSources(result.uae_sources);
      }
    } else {
      throw new Error('Local API is offline. Run "node scripts/server.js" or enter your GitHub Repo in Settings.');
    }

    if (!result?.jobs || !Array.isArray(result.jobs)) {
      console.warn('[JobRadar] Invalid jobs response:', result);
      await storage.setLastSync({ status: 'error', error: 'Invalid response', at: new Date().toISOString() });
      await refreshBadgeFromStorage();
      return { newJobs: 0, error: 'Invalid response' };
    }

    // Filter by category and strict 24-hour posting age
    const filtered = result.jobs.filter((job) => {
      if (!isWithinPostingAge(job, 24)) return false;
      if (categories.length === 0) return true;
      return categories.includes(job.match_category);
    });

    // Find truly new, Ethiopia-eligible jobs (not seen by extension before)
    const knownFingerprints = await storage.getKnownFingerprints();
    const newJobs = filtered.filter(
      (job) => !knownFingerprints.has(job.fingerprint) && isEthiopiaEligible(job)
    );

    // Store all filtered jobs locally (storage.saveJobs also prunes expired jobs)
    await storage.saveJobs(filtered);

    // Show notification for new ones
    if (settings.notificationsEnabled && newJobs.length > 0) {
      newJobCount = newJobs.length;
      for (const job of newJobs.slice(0, 3)) {
        await showJobNotification(job);
      }
      if (newJobs.length > 3) {
        await chrome.notifications.create(`jobradar-bulk-${Date.now()}`, {
          type: 'basic',
          iconUrl: 'icons/icon48.png',
          title: `JobRadar — ${newJobs.length} new jobs found`,
          message: `Tap to view all ${newJobs.length} new matching jobs`,
          priority: 1,
        });
      }
    }

    // Update badge from actual eligible 24h jobs in storage
    const badgeCount = await refreshBadgeFromStorage();

    await storage.setLastSync({
      status: 'ok',
      at: new Date().toISOString(),
      newJobs: newJobCount,
      totalJobs: badgeCount,
    });

    console.log(`[JobRadar] Sync complete: ${newJobs.length} new eligible, ${badgeCount} available`);
    return { newJobs: newJobCount, badgeCount };

  } catch (err) {
    console.error('[JobRadar] Sync error:', err.message);
    await storage.setLastSync({
      status: 'error',
      error: err.message,
      at: new Date().toISOString(),
    });
    await refreshBadgeFromStorage();
    return { newJobs: 0, error: err.message };
  }
}

function updateBadge(count) {
  const safeCount = Number.isFinite(Number(count)) ? Math.max(0, Math.floor(Number(count))) : 0;
  chrome.action.setBadgeText({ text: formatBadgeText(safeCount) });
  chrome.action.setBadgeBackgroundColor({ color: safeCount > 0 ? '#e74c3c' : '#6b7280' });
}

// Handle notification clicks → open apply URL
chrome.notifications.onClicked.addListener(async (notifId) => {
  if (notifId.startsWith('jobradar-job-')) {
    const fp = notifId.replace('jobradar-job-', '');
    const job = await storage.getJobByFingerprint(fp);
    if (job?.url) {
      chrome.tabs.create({ url: job.url });
    }
  } else if (notifId.startsWith('jobradar-bulk-')) {
    chrome.action.openPopup();
  }
  chrome.notifications.clear(notifId);
});

chrome.notifications.onButtonClicked.addListener(async (notifId, btnIdx) => {
  if (notifId.startsWith('jobradar-job-') && btnIdx === 0) {
    const fp = notifId.replace('jobradar-job-', '');
    const job = await storage.getJobByFingerprint(fp);
    if (job?.url) {
      chrome.tabs.create({ url: job.url });
    }
    chrome.notifications.clear(notifId);
  }
});

