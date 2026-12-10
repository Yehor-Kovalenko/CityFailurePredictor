package com.citydisruptors.decision_service.config.incident;

import feign.Client;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.boot.ssl.SslBundle;
import org.springframework.boot.ssl.SslBundles;
import org.springframework.cloud.client.loadbalancer.LoadBalancerClient;
import org.springframework.cloud.loadbalancer.support.LoadBalancerClientFactory;
import org.springframework.cloud.openfeign.loadbalancer.FeignBlockingLoadBalancerClient;
import org.springframework.cloud.openfeign.loadbalancer.LoadBalancerFeignRequestTransformer;
import org.springframework.test.util.ReflectionTestUtils;

import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSocketFactory;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class IncidentLookupConfigTest {

    @Test
    @SuppressWarnings("unchecked")
    void mtlsClientIsLoadBalancedAndPresentsTheCertificateOfTheMtlsBundle() {
        SSLSocketFactory socketFactory = mock(SSLSocketFactory.class);
        SSLContext sslContext = mock(SSLContext.class);
        SslBundle bundle = mock(SslBundle.class);
        SslBundles bundles = mock(SslBundles.class);
        ObjectProvider<LoadBalancerFeignRequestTransformer> transformers = mock(ObjectProvider.class);

        when(sslContext.getSocketFactory()).thenReturn(socketFactory);
        when(bundle.createSslContext()).thenReturn(sslContext);
        when(bundles.getBundle(IncidentLookupConfig.SSL_BUNDLE)).thenReturn(bundle);
        when(transformers.orderedStream()).thenReturn(Stream.empty());

        Client client = new IncidentLookupConfig().mtlsFeignClient(
                bundles, mock(LoadBalancerClient.class), mock(LoadBalancerClientFactory.class), transformers);

        assertThat(client).isInstanceOf(FeignBlockingLoadBalancerClient.class);

        Client delegate = ((FeignBlockingLoadBalancerClient) client).getDelegate();
        assertThat(delegate).isInstanceOf(Client.Default.class);
        assertThat(ReflectionTestUtils.getField(delegate, "sslContextFactory")).isSameAs(socketFactory);
    }
}
