import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.material.FluidState;
import java.io.*;

public class BlockDump {
    public static void main(String[] a) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        PrintWriter out = new PrintWriter(new FileWriter(a[0]));
        for (Block b : BuiltInRegistries.BLOCK) {
            String name = BuiltInRegistries.BLOCK.getKey(b).toString();
            BlockState def = b.defaultBlockState();
            for (BlockState s : b.getStateDefinition().getPossibleStates()) {
                StringBuilder sb = new StringBuilder();
                sb.append(s.toString().replace("Block{", "").replace("}", ""));
                int f = 0;
                if (s.isAir()) f |= 1;
                // (22/12) 26.4 has no blocksMotion(): a tag (blocks_motion_in_heightmap), empty without a data pack:
                // build_blocks3d.py sets this bit from the tags of world3d_<ver>.json.gz. Up to 26.3: s.blocksMotion()
                if (net.minecraft.world.level.levelgen.Heightmap.Types.OCEAN_FLOOR.isOpaque().test(s)) f |= 2;
                if (s.isSolid()) f |= 4;
                if (s.canBeReplaced()) f |= 8;
                FluidState fl = s.getFluidState();
                if (!fl.isEmpty()) f |= 16;
                if (s.canOcclude()) f |= 32;
                if (s.isFaceSturdy(EmptyBlockGetter.INSTANCE, BlockPos.ZERO, Direction.UP)) f |= 64;
                if (s.isCollisionShapeFullBlock(EmptyBlockGetter.INSTANCE, BlockPos.ZERO)) f |= 128;
                if (s.isSolidRender()) f |= 256;
                if (s == def) f |= 512;
                if (s.isFaceSturdy(EmptyBlockGetter.INSTANCE, BlockPos.ZERO, Direction.DOWN)) f |= 1024;
                if (s.isFaceSturdy(EmptyBlockGetter.INSTANCE, BlockPos.ZERO, Direction.NORTH)) f |= 2048;
                String fluid = fl.isEmpty() ? "-" : BuiltInRegistries.FLUID.getKey(fl.getType()).toString() + ":" + fl.getAmount();
                int col = s.getMapColor(EmptyBlockGetter.INSTANCE, BlockPos.ZERO).col;
                out.println(sb + "\t" + f + "\t" + fluid + "\t" + s.getLightEmission() + "\t" + col + "\t" + s.getLightDampening());
            }
        }
        out.close();
    }
}
