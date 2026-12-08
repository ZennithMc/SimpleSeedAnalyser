import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Rotation;
import net.minecraft.world.level.block.Mirror;
import net.minecraft.world.level.block.state.BlockState;
import java.io.*;

public class RotDump {
    static String n(BlockState s) { return s.toString().replace("Block{", "").replace("}", ""); }
    public static void main(String[] a) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        PrintWriter out = new PrintWriter(new FileWriter(a[0]));
        for (Block b : BuiltInRegistries.BLOCK) {
            for (BlockState s : b.getStateDefinition().getPossibleStates()) {
                int st = 0;
                for (Direction d : Direction.values())
                    if (s.isFaceSturdy(EmptyBlockGetter.INSTANCE, BlockPos.ZERO, d)) st |= 1 << d.ordinal();
                out.println(n(s) + "\t" + n(s.rotate(Rotation.CLOCKWISE_90)) + "\t" + n(s.rotate(Rotation.CLOCKWISE_180))
                    + "\t" + n(s.rotate(Rotation.COUNTERCLOCKWISE_90)) + "\t" + n(s.mirror(Mirror.LEFT_RIGHT))
                    + "\t" + n(s.mirror(Mirror.FRONT_BACK)) + "\t" + st);
            }
        }
        out.close();
    }
}
