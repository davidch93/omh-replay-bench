import com.dch.tutorial.beam.policy.DatePartitionedFileNamingPolicy;
import com.dch.tutorial.beam.transform.KafkaRecordTransformer;
import com.dch.tutorial.beam.transform.TombStoneRecordFilter;
import java.util.Map;
import org.apache.beam.sdk.Pipeline;
import org.apache.beam.sdk.io.FileBasedSink;
import org.apache.beam.sdk.io.TextIO;
import org.apache.beam.sdk.io.fs.ResourceId;
import org.apache.beam.sdk.transforms.Create;
import org.apache.beam.sdk.transforms.Filter;
import org.apache.beam.sdk.transforms.windowing.FixedWindows;
import org.apache.beam.sdk.transforms.windowing.Window;
import org.apache.beam.sdk.values.TimestampedValue;
import org.apache.kafka.clients.consumer.KafkaConsumer;
import org.apache.kafka.common.serialization.StringDeserializer;
import org.joda.time.Duration;
import org.joda.time.Instant;

/** KafkaWriteJsonToGcsApplication with no broker: a client starts, then an event and a tombstone in, one file out. */
public class JsonSmoke {

    public static void main(String... args) {
        Instant time = new Instant(1577873100000L);
        String event = "{\"schema\":{},\"payload\":{\"ts_ms\":1577873100000,\"op\":\"c\","
                + "\"source\":{\"table\":\"t\"},\"before\":null,\"after\":{\"id\":1}}}";
        ResourceId resource = FileBasedSink.convertToFileResourceIfPossible(args[0]);

        Map<String, Object> settings = Map.of("bootstrap.servers", "localhost:9");
        new KafkaConsumer<>(settings, new StringDeserializer(), new StringDeserializer()).close();

        Pipeline pipeline = Pipeline.create();
        pipeline
                .apply(Create.timestamped(
                        TimestampedValue.of(event, time),
                        TimestampedValue.of("{\"schema\":null,\"payload\":null}", time)))
                .apply(Window.<String>into(FixedWindows.of(Duration.standardMinutes(5))))
                .apply(Filter.by(TombStoneRecordFilter.filter()))
                .apply(KafkaRecordTransformer.transform())
                .apply(TextIO.write()
                        .to(DatePartitionedFileNamingPolicy.withNaming(resource))
                        .withTempDirectory(resource.getCurrentDirectory())
                        .withWindowedWrites()
                        .withNumShards(1));
        pipeline.run().waitUntilFinish();
    }
}
