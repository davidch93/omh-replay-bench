import com.dch.tutorial.kafka.deserializer.UserDeserializer;
import com.dch.tutorial.kafka.model.User;
import com.dch.tutorial.kafka.serializer.UserSerializer;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Map;
import org.apache.kafka.clients.consumer.KafkaConsumer;
import org.apache.kafka.clients.producer.KafkaProducer;
import org.apache.kafka.common.serialization.LongDeserializer;
import org.apache.kafka.common.serialization.LongSerializer;

/** Starts a producer and a consumer of users, with no broker, and takes the user in args through the serializers. */
public class KafkaSmoke {

    public static void main(String... args) {
        Map<String, Object> settings = Map.of("bootstrap.servers", "localhost:9", "group.id", "smoke");
        new KafkaProducer<>(settings, new LongSerializer(), new UserSerializer()).close(Duration.ZERO);
        new KafkaConsumer<>(settings, new LongDeserializer(), new UserDeserializer()).close(Duration.ZERO);

        UserDeserializer deserializer = new UserDeserializer();
        User user = deserializer.deserialize("users", args[0].getBytes(StandardCharsets.UTF_8));
        User again = deserializer.deserialize("users", new UserSerializer().serialize("users", user));
        if (!again.toString().contains("Ada") || !again.toString().equals(user.toString())) {
            throw new AssertionError("read " + user + ", then " + again);
        }
    }
}
