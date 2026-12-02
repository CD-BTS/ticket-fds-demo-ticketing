package com.bts.demoticketing.integration.bts;

import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** 기동 직후와 이후 주기적으로 공연을 BTS에 동기화한다. 공연 생성 API가 없으므로 seed·DB 변경은 다음 주기에 반영된다. */
@Component
@ConditionalOnProperty(name="demo.jobs.enabled",havingValue="true",matchIfMissing=true)
public class ConcertSyncJobs {
    private final ConcertSyncService sync;
    public ConcertSyncJobs(ConcertSyncService sync){this.sync=sync;}
    @Scheduled(initialDelay=0,fixedDelayString="${bts.concert-sync-ms:600000}")
    public void syncConcerts(){
        try{sync.syncAll();}catch(RuntimeException e){org.slf4j.LoggerFactory.getLogger(ConcertSyncJobs.class).warn("Concert sync will retry");}
    }
    /**
     * 실패한 공연이 있으면 정규 주기(기본 10분)를 기다리지 않고 짧은 주기로 다시 보낸다.
     * BTS가 막 기동해 첫 요청이 늦거나, 요청 제한·일시 장애로 실패한 경우 몇십 초 안에 회복된다.
     */
    @Scheduled(initialDelayString="${bts.concert-sync-retry-ms:30000}",fixedDelayString="${bts.concert-sync-retry-ms:30000}")
    public void retryFailedConcerts(){
        if(sync.hasPendingFailures())syncConcerts();
    }
}
