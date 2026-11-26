package com.bts.demoticketing.integration.bts;

import java.net.URI;
import java.util.Arrays;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
public class BtsSettings {
    // 점(.)·콜론(:)이 없는 한 단어 호스트 이름만 받는다. Docker/Compose 서비스 이름(bts 등) 같은 내부 이름만
    // 허용하려는 것이다. 공개 도메인(example.com)이나 IP 리터럴은 http 예외로 지정할 수 없다.
    private static final Pattern INTERNAL_HOST = Pattern.compile("[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?");

    public final boolean enabled;
    public final String baseUrl,serviceId,apiKey;

    public BtsSettings(boolean enabled,String baseUrl,String serviceId,String apiKey) {
        this(enabled,baseUrl,serviceId,apiKey,"");
    }

    /**
     * @param insecureHosts 루프백이 아니어도 http를 허용할 내부 호스트 이름 목록(쉼표 구분, #65).
     *                      같은 Docker 네트워크 안의 BTS(http://bts:8080)처럼 외부를 거치지 않는 경로에만 쓴다.
     */
    @Autowired
    public BtsSettings(@Value("${bts.enabled:false}") boolean enabled,
            @Value("${bts.base-url:}") String baseUrl,@Value("${bts.service-id}") String serviceId,
            @Value("${bts.api-key:}") String apiKey,
            @Value("${bts.allow-insecure-hosts:}") String insecureHosts) {
        this.enabled=enabled; this.baseUrl=baseUrl; this.serviceId=serviceId; this.apiKey=apiKey;
        Set<String> allowedHttpHosts=parseInsecureHosts(insecureHosts);
        if(serviceId.isBlank()||serviceId.length()>50)throw new IllegalArgumentException("Invalid BTS service ID");
        if(enabled){
            if(apiKey.isBlank()||apiKey.indexOf('\r')>=0||apiKey.indexOf('\n')>=0)throw new IllegalArgumentException("Enabled BTS delivery requires a valid service key");
            URI uri=URI.create(baseUrl);
            boolean local="localhost".equals(uri.getHost())||"127.0.0.1".equals(uri.getHost())||"::1".equals(uri.getHost());
            boolean internal=uri.getHost()!=null&&allowedHttpHosts.contains(uri.getHost().toLowerCase(Locale.ROOT));
            if(uri.getHost()==null||uri.getUserInfo()!=null||uri.getQuery()!=null||uri.getFragment()!=null||
                    !("https".equals(uri.getScheme())||((local||internal)&&"http".equals(uri.getScheme()))))
                throw new IllegalArgumentException("BTS URL must use HTTPS except on loopback or BTS_ALLOW_INSECURE_HOSTS");
        }
    }

    private static Set<String> parseInsecureHosts(String value){
        Set<String> hosts=Arrays.stream(value.split(",")).map(String::trim).filter(s->!s.isEmpty())
                .map(s->s.toLowerCase(Locale.ROOT)).collect(Collectors.toUnmodifiableSet());
        for(String host:hosts){
            if(!INTERNAL_HOST.matcher(host).matches())
                throw new IllegalArgumentException("BTS_ALLOW_INSECURE_HOSTS accepts single-label internal host names only: "+host);
        }
        return hosts;
    }
}
