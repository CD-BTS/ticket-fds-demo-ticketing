package com.bts.demoticketing.outbox;

import java.time.LocalDateTime;
import java.util.*;
import org.springframework.jdbc.core.*;
import org.springframework.stereotype.Repository;

@Repository
public class OutboxRepository {
    private final JdbcTemplate jdbc;
    public OutboxRepository(JdbcTemplate jdbc){this.jdbc=jdbc;}
    public record Message(long id,long userId,String serviceId,String externalId,String aggregateId,String eventType,
            LocalDateTime occurredAt,String metadata,String payload,String lease,int attempts){}
    private final RowMapper<Message> mapper=(r,n)->new Message(r.getLong("id"),r.getLong("user_id"),r.getString("service_id"),
            r.getString("external_event_id"),r.getString("aggregate_id"),r.getString("event_type"),
            r.getObject("occurred_at_utc",LocalDateTime.class),r.getString("metadata"),r.getString("payload"),
            r.getString("lease_token"),r.getInt("retries"));

    public void append(long user,String service,String booking,String type,LocalDateTime occurred,String metadata,LocalDateTime now){
        jdbc.update("""
                INSERT INTO outbox_events(user_id,service_id,external_event_id,business_transition_id,aggregate_id,
                event_type,occurred_at_utc,metadata,next_attempt_at,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                """,user,service,UUID.randomUUID().toString(),booking+":"+type,booking,type,occurred,metadata,now,now);
    }

    /** 예매 그룹(aggregate) 순서를 따르되 전이 ID는 티켓 단위라 같은 예매의 여러 좌석이 충돌하지 않는다. */
    public void appendCheckIn(long user,String service,String booking,String ticket,LocalDateTime occurred,String metadata,LocalDateTime now){
        jdbc.update("""
                INSERT INTO outbox_events(user_id,service_id,external_event_id,business_transition_id,aggregate_id,
                event_type,occurred_at_utc,metadata,next_attempt_at,created_at)
                VALUES(?,?,?,?,?,'CHECK_IN',?,?,?,?)
                """,user,service,UUID.randomUUID().toString(),ticket+":CHECK_IN",booking,occurred,metadata,now,now);
    }

    public long appendAttempt(long user,String service,String attempt,long journal,LocalDateTime occurred,String metadata,LocalDateTime now){
        String transition="attempt-event:"+journal;
        jdbc.update("""
            INSERT INTO outbox_events(user_id,service_id,external_event_id,business_transition_id,aggregate_id,
            event_type,occurred_at_utc,metadata,next_attempt_at,created_at)
            VALUES(?,?,?,?,?,'BOOKING_ATTEMPT',?,?,?,?)
            """,user,service,UUID.randomUUID().toString(),transition,"attempt:"+attempt,occurred,metadata,now,now);
        return jdbc.queryForObject("SELECT id FROM outbox_events WHERE business_transition_id=? AND event_type='BOOKING_ATTEMPT'",Long.class,transition);
    }

    /**
     * 실제 정책 적용 기록 (#67). 멱등 키는 결정과 결과로 정해지므로 같은 적용을 다시 적재해도 행이 늘지 않는다.
     * external_event_id가 BTS의 externalApplicationId다. 적재할 때 한 번 정하고 재시도에서 바꾸지 않는다.
     */
    public void appendPolicyApplication(long user,String service,long decision,String result,LocalDateTime applied,String metadata,LocalDateTime now){
        jdbc.update("""
                INSERT INTO outbox_events(user_id,service_id,external_event_id,business_transition_id,aggregate_id,
                event_type,occurred_at_utc,metadata,next_attempt_at,created_at)
                VALUES(?,?,?,?,?,'POLICY_APPLICATION',?,?,?,?) ON DUPLICATE KEY UPDATE id=id
                """,user,service,"pa-"+decision+"-"+result,"policy:"+decision+":"+result,"policy:"+decision,applied,metadata,now,now);
    }

    public Optional<Message> claim(LocalDateTime now,String serviceId){
        List<Message> rows=jdbc.query("""
                SELECT e.* FROM outbox_events e
                WHERE e.service_id=? AND ((e.delivery_status IN ('PENDING','RETRY') AND e.next_attempt_at<=?)
                    OR (e.delivery_status='IN_FLIGHT' AND e.locked_until<=?))
                AND (e.event_type IN ('BOOKING_ATTEMPT','POLICY_APPLICATION') OR NOT EXISTS (SELECT 1 FROM outbox_events older WHERE older.service_id=e.service_id AND older.aggregate_id=e.aggregate_id
                    AND older.id<e.id AND older.delivery_status<>'SENT'))
                ORDER BY e.id LIMIT 1 FOR UPDATE SKIP LOCKED
                """,mapper,serviceId,now,now);
        if(rows.isEmpty())return Optional.empty();
        Message m=rows.get(0);
        String lease=UUID.randomUUID().toString();
        jdbc.update("UPDATE outbox_events SET delivery_status='IN_FLIGHT',lease_token=?,locked_until=?,retries=retries+1 WHERE id=?",lease,now.plusSeconds(60),m.id());
        return Optional.of(new Message(m.id(),m.userId(),m.serviceId(),m.externalId(),m.aggregateId(),m.eventType(),m.occurredAt(),m.metadata(),m.payload(),lease,m.attempts()+1));
    }

    public void freeze(Message m,String payload){
        if(jdbc.update("UPDATE outbox_events SET payload=? WHERE id=? AND lease_token=? AND payload IS NULL",payload,m.id(),m.lease())!=1)
            throw new IllegalStateException("Outbox lease lost before payload freeze");
    }
    public void sent(Message m,long eventId,LocalDateTime now){
        jdbc.update("""
                UPDATE outbox_events SET delivery_status='SENT',bts_event_id=?,sent_at=?,locked_until=NULL,
                lease_token=NULL,last_error_code=NULL WHERE id=? AND lease_token=?
                """,eventId,now,m.id(),m.lease());
    }
    /**
     * BTS 요청 제한(429). 시도 횟수(8회 한도)에 넣지 않고 RETRY로 둔다. Retry-After가 있으면 그만큼(최대 300초),
     * 없으면 지금까지의 시도 횟수에 따른 백오프만큼 기다린다. 요청 제한 때문에 이벤트가 FAILED로 유실되지 않는다.
     */
    public void rateLimited(Message m,long retryAfterSeconds,LocalDateTime now){
        long delay=retryAfterSeconds>0?Math.min(300,retryAfterSeconds):Math.min(300,1L<<Math.min(m.attempts(),8));
        jdbc.update("""
                UPDATE outbox_events SET delivery_status='RETRY',last_error_code='TOO_MANY_REQUESTS',next_attempt_at=?,
                locked_until=NULL,lease_token=NULL,retries=GREATEST(retries-1,0) WHERE id=? AND lease_token=?
                """,now.plusSeconds(delay),m.id(),m.lease());
    }
    public void failed(Message m,String code,boolean retry,LocalDateTime now){
        boolean again=retry&&m.attempts()<8;
        long delay=Math.min(300,1L<<Math.min(m.attempts(),8));
        jdbc.update("""
                UPDATE outbox_events SET delivery_status=?,last_error_code=?,next_attempt_at=?,
                locked_until=NULL,lease_token=NULL WHERE id=? AND lease_token=?
                """,again?"RETRY":"FAILED",code,now.plusSeconds(delay),m.id(),m.lease());
    }
}
