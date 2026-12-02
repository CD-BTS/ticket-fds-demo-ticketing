package com.bts.demoticketing.integration.bts;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import com.bts.demoticketing.concert.entity.Concert;
import com.bts.demoticketing.concert.repository.ConcertRepository;

/**
 * Demo 공연을 BTS에 등록·갱신한다 (#46, ticket-fds-admin docs/concert-integration.md).
 * BTS PUT은 멱등이므로 전체 공연을 주기적으로 다시 보내도 중복이 생기지 않는다.
 * 실패는 공연 단위로 격리하고 다음 주기에 재시도하며, 이벤트 전송·예매 흐름을 막지 않는다.
 */
@Service
public class ConcertSyncService {
    private static final Logger log = LoggerFactory.getLogger(ConcertSyncService.class);
    private final ConcertRepository concerts;
    private final BtsClient bts;
    private final BtsSettings settings;
    /** 마지막 동기화에서 실패한 공연이 있었는지. 있으면 짧은 주기로 다시 시도한다(ConcertSyncJobs). */
    private volatile boolean pendingFailures;

    public ConcertSyncService(ConcertRepository concerts, BtsClient bts, BtsSettings settings) {
        this.concerts = concerts; this.bts = bts; this.settings = settings;
    }

    /** @return BTS에 반영한 공연 수 (BTS 비활성이면 0) */
    public int syncAll() {
        if (!settings.enabled) return 0;
        int synced = 0;
        boolean failed = false;
        for (Concert concert : concerts.findAllByOrderByStartAtAscPublicIdAsc()) {
            try {
                bts.upsertConcert(concert.getPublicId(), concert.getTitle(), concert.getStartAt(), concert.getEndAt(), concert.getVenue());
                synced++;
            } catch (RuntimeException e) {
                failed = true;
                String code = e instanceof BtsClient.DeliveryFailure failure ? failure.code : e.getClass().getSimpleName();
                log.warn("Concert sync to BTS failed; will retry (concertId={}, code={})", concert.getPublicId(), code);
                // 요청 제한이면 남은 공연도 거절될 것이므로 이번 주기는 멈춘다.
                if (e instanceof BtsClient.DeliveryFailure failure && failure.rateLimited()) break;
            }
        }
        pendingFailures = failed;
        return synced;
    }

    public boolean hasPendingFailures() {
        return pendingFailures;
    }
}
