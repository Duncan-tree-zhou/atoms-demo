import { act } from '@testing-library/react';
import type { Session } from '@/features/console/types';
import { worker } from '@/mocks/browser';
import {
  adminInviteRequestsUrl,
  adminInvitesUrl,
  adminOverviewUrl,
  adminSessionsUrl,
  adminUsageSessionsUrl,
  adminUsersUrl,
  authChangePasswordUrl,
  authInviteRequestsUrl,
  authLoginUrl,
  authLogoutUrl,
  authMeUrl,
  authRegisterUrl,
  authRegistrationConfigUrl,
  configureMockAdminRuntime,
  configureMockAuth,
  getMockInviteRequests,
  MOCK_ADMIN_ID,
  MOCK_ADMIN_USER,
  MOCK_FIXTURE_USER,
  MOCK_USER_ID,
  seedMockAccount,
  seedMockInvite,
  seedMockInviteRequest,
  setMockAuthUser,
} from '@/mocks/handlers';
import { env } from '@/shared/config/env';
import {
  ASSET_ID,
  makeActivitySnapshotFrame,
  makeAssetDeletedFrame,
  makeAssetUpdatedFrame,
  makeDeleteProgress,
  makeDeleteProgressFrame,
  makeMediaAsset,
  makeMediaAssetVariant,
  makeMediaQuota,
  makeMessage,
  makeNotificationAvailability,
  makeNotificationEmail,
  makeNotificationWebhook,
  makePersistedThinking,
  makePersistedToolCall,
  makePersistedToolResult,
  makePlan,
  makePlanFrame,
  makeProgress,
  makeProgressFrame,
  makeProviderUsage,
  makeSession,
  makeSessionDeletedFrame,
  makeSessionNotifications,
  makeSessionRouteConfig,
  makeSessionUsage,
  makeSiteDataCollection,
  makeSiteDataRecord,
  makeSiteDataResponse,
  makeSiteDataStatsCollection,
  makeSiteDataStatsResponse,
  makeSiteShareKit,
  makeSiteShareUrl,
  makeThinkingDelta,
  makeThinkingEnd,
  makeToolCall,
  makeToolResult,
  makeTurnRecord,
  makeUsageSessionsResponse,
  OTHER_SESSION_ID,
  PLAN_ID,
  publishedUrl,
  SAMPLE_SHA256,
  SESSION_ID,
  VIDEO_ASSET_ID,
} from './fixtures';
import { MockWebSocket } from './mock-websocket';

export {
  ASSET_ID,
  adminInviteRequestsUrl,
  adminInvitesUrl,
  adminOverviewUrl,
  adminSessionsUrl,
  adminUsageSessionsUrl,
  adminUsersUrl,
  authChangePasswordUrl,
  authInviteRequestsUrl,
  authLoginUrl,
  authLogoutUrl,
  authMeUrl,
  authRegisterUrl,
  authRegistrationConfigUrl,
  configureMockAdminRuntime,
  configureMockAuth,
  getMockInviteRequests,
  MOCK_ADMIN_ID,
  MOCK_ADMIN_USER,
  MOCK_FIXTURE_USER,
  MOCK_USER_ID,
  makeActivitySnapshotFrame,
  makeAssetDeletedFrame,
  makeAssetUpdatedFrame,
  makeDeleteProgress,
  makeDeleteProgressFrame,
  makeMediaAsset,
  makeMediaAssetVariant,
  makeMediaQuota,
  makeMessage,
  makeNotificationAvailability,
  makeNotificationEmail,
  makeNotificationWebhook,
  makePersistedThinking,
  makePersistedToolCall,
  makePersistedToolResult,
  makePlan,
  makePlanFrame,
  makeProgress,
  makeProgressFrame,
  makeProviderUsage,
  makeSession,
  makeSessionDeletedFrame,
  makeSessionNotifications,
  makeSessionRouteConfig,
  makeSessionUsage,
  makeSiteDataCollection,
  makeSiteDataRecord,
  makeSiteDataResponse,
  makeSiteDataStatsCollection,
  makeSiteDataStatsResponse,
  makeSiteShareKit,
  makeSiteShareUrl,
  makeThinkingDelta,
  makeThinkingEnd,
  makeToolCall,
  makeToolResult,
  makeTurnRecord,
  makeUsageSessionsResponse,
  OTHER_SESSION_ID,
  PLAN_ID,
  publishedUrl,
  SAMPLE_SHA256,
  SESSION_ID,
  seedMockAccount,
  seedMockInvite,
  seedMockInviteRequest,
  setMockAuthUser,
  VIDEO_ASSET_ID,
  worker,
};

export const sessionsUrl = `${env.API_URL}/sessions`;
export const sessionUrl = (id = SESSION_ID) => `${env.API_URL}/sessions/${id}`;
export const messagesUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/messages`;
export const turnsUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/turns`;
export const dataUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/data`;
export const dataStatsUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/data/stats`;
export const dataExportCsvUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/data/export.csv`;
export const notificationsUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/notifications`;
export const usageUrl = `${env.API_URL}/usage/sessions`;
export const configUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/config`;
export const shareUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/share`;
export const shareQrUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/share/qr`;
export const approvePlanUrl = (planId: string, id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/plans/${planId}/approve`;
export const publishUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/publish`;
export const deleteCleanupUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/delete`;
export const assetsUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/assets`;
export const assetUploadsUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/assets/uploads`;
export const assetUploadUrl = (uploadId: string, id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/assets/uploads/${uploadId}`;
export const assetUploadPartUrl = (
  uploadId: string,
  partNo: number,
  id = SESSION_ID,
) => `${env.API_URL}/sessions/${id}/assets/uploads/${uploadId}/parts/${partNo}`;
export const assetUploadCompleteUrl = (uploadId: string, id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/assets/uploads/${uploadId}/complete`;
export const assetUrl = (assetId = ASSET_ID, id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/assets/${assetId}`;
export const assetContentUrl = (assetId = ASSET_ID, id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/assets/${assetId}/content`;

export function installMockWebSocket() {
  MockWebSocket.reset();
  vi.stubGlobal('WebSocket', MockWebSocket);
}

export function latestSocket(): MockWebSocket {
  const socket = MockWebSocket.latest();
  if (!socket) throw new Error('No WebSocket was opened');
  return socket;
}

export async function emitFrame(socket: MockWebSocket, frame: unknown) {
  await act(async () => {
    socket.emit(frame);
  });
}

export async function emitFrames(socket: MockWebSocket, frames: unknown[]) {
  await act(async () => {
    socket.emitMany(frames);
  });
}

export async function connectSocket(socket: MockWebSocket, session: Session) {
  await act(async () => {
    socket.simulateOpen();
    socket.emit({ type: 'ready', session });
  });
}

export async function closeSocketFromServer(socket: MockWebSocket) {
  await act(async () => {
    socket.serverClose();
  });
}

export function stubClipboard(writeText: (text: string) => Promise<void>) {
  const original = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText },
  });
  return () => {
    if (original) {
      Object.defineProperty(navigator, 'clipboard', original);
    } else {
      Reflect.deleteProperty(navigator, 'clipboard');
    }
  };
}

export function makeHistory() {
  return [
    makeMessage('u1', 'user', 'Build a coffee shop landing page'),
    makeMessage('a1', 'assistant', 'I built a coffee shop page.'),
  ];
}
