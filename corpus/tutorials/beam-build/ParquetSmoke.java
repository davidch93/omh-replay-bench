import com.dch.tutorial.beam.transform.DatePartitionedFileNaming;
import com.dch.tutorial.beam.transform.KafkaRecordTransformer;
import com.dch.tutorial.beam.transform.TombStoneRecordFilter;
import org.apache.avro.Schema;
import org.apache.avro.generic.GenericRecord;
import org.apache.beam.sdk.Pipeline;
import org.apache.beam.sdk.coders.Coder;
import org.apache.beam.sdk.io.FileIO;
import org.apache.beam.sdk.io.parquet.ParquetIO;
import org.apache.beam.sdk.transforms.Create;
import org.apache.beam.sdk.transforms.Filter;
import org.apache.beam.sdk.transforms.windowing.FixedWindows;
import org.apache.beam.sdk.transforms.windowing.Window;
import org.apache.beam.sdk.values.TimestampedValue;
import org.joda.time.Duration;
import org.joda.time.Instant;

/** KafkaWriteParquetToGcsApplication's pipeline after the read: one event and one tombstone in, one file out. */
public class ParquetSmoke {

    public static void main(String... args) throws Exception {
        Instant time = new Instant(1577873100000L);
        String event = "{\"schema\":{},\"payload\":{\"ts_ms\":1577873100000,\"op\":\"c\","
                + "\"source\":{\"table\":\"t\"},\"before\":null,\"after\":{\"id\":1}}}";

        Pipeline pipeline = Pipeline.create();
        pipeline
                .apply(Create.timestamped(
                        TimestampedValue.of(event, time),
                        TimestampedValue.of("{\"schema\":null,\"payload\":null}", time)))
                .apply(Window.<String>into(FixedWindows.of(Duration.standardMinutes(5))))
                .apply(Filter.by(TombStoneRecordFilter.filter()))
                .apply(KafkaRecordTransformer.transform())
                .setCoder(coder())
                .apply(FileIO.<GenericRecord>write()
                        .via(ParquetIO.sink(KafkaRecordTransformer.SCHEMA))
                        .to(args[0])
                        .withNaming(DatePartitionedFileNaming.withNaming())
                        .withNumShards(1));
        pipeline.run().waitUntilFinish();
    }

    /** AvroCoder, which Beam 2.46 moved out of the core. */
    @SuppressWarnings("unchecked")
    private static Coder<GenericRecord> coder() throws Exception {
        Class<?> coder;
        try {
            coder = Class.forName("org.apache.beam.sdk.extensions.avro.coders.AvroCoder");
        } catch (ClassNotFoundException e) {
            coder = Class.forName("org.apache.beam.sdk.coders.AvroCoder");
        }
        return (Coder<GenericRecord>) coder.getMethod("of", Class.class, Schema.class)
                .invoke(null, GenericRecord.class, KafkaRecordTransformer.SCHEMA);
    }
}
