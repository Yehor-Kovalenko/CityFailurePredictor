package com.citydisruptors.decision_service.config.incident;

import com.citydisruptors.decision_service.client.IncidentClient;
import feign.Client;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.ssl.SslBundles;
import org.springframework.cloud.client.loadbalancer.LoadBalancerClient;
import org.springframework.cloud.loadbalancer.support.LoadBalancerClientFactory;
import org.springframework.cloud.openfeign.EnableFeignClients;
import org.springframework.cloud.openfeign.loadbalancer.FeignBlockingLoadBalancerClient;
import org.springframework.cloud.openfeign.loadbalancer.LoadBalancerFeignRequestTransformer;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * Creates the incident client, unless the lookup is switched off. With the "mtls"
 * profile the incident service only accepts clients with a certificate of the
 * internal CA, so the call goes out with the certificate of this service
 * (the "mtls" SSL bundle), as in the reporting service.
 */
@Configuration
@EnableFeignClients(clients = IncidentClient.class)
@ConditionalOnProperty(name = "app.decision.traffic.incident-lookup.enabled", havingValue = "true", matchIfMissing = true)
public class IncidentLookupConfig {

    static final String SSL_BUNDLE = "mtls";

    @Bean
    @ConditionalOnProperty(name = "app.mtls.enabled", havingValue = "true")
    public Client mtlsFeignClient(
            SslBundles sslBundles,
            LoadBalancerClient loadBalancerClient,
            LoadBalancerClientFactory loadBalancerClientFactory,
            ObjectProvider<LoadBalancerFeignRequestTransformer> transformers
    ) {
        Client delegate = new Client.Default(
                sslBundles.getBundle(SSL_BUNDLE).createSslContext().getSocketFactory(), null);

        return new FeignBlockingLoadBalancerClient(
                delegate, loadBalancerClient, loadBalancerClientFactory, transformers.orderedStream().toList());
    }
}
